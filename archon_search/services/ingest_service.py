"""The ingest use case: the checks of a request, and the one execution step that calls the pipeline.

Nothing is written, and no slot is held, after a refusal.  Every failure the interfaces render is a
:class:`~archon_search.services.service_error.ServiceError`; any other exception propagates.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from archon_search import constants as _constants
from archon_search._path_safety import (
    PathUnsafeError,
    unsafe_glob_detail,
    unsafe_path_detail,
    validate_glob_pattern,
    validate_ingest_path,
    validate_ingest_source,
)
from archon_search._types import (
    IngestError,
    IngestTooManyFilesError,
    _file_exceeds_limit,
)
from archon_search.collection_meta import CollectionMeta
from archon_search.config import resolve_active_model
from archon_search.constants import INGEST_ALL_FILES_GLOB, _validate_segment_safe
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.jobs.model import JobStatus
from archon_search.services.collection_job import refuse_unwritable_collection
from archon_search.services.collection_lock import acquire_collection_lock
from archon_search.services.collection_runtime import JobIngest
from archon_search.services.collections_service import UNSTORABLE_NAME_DETAIL
from archon_search.services.ingest_command import (
    FileCallback,
    IngestCommand,
    IngestDocument,
    ItemResult,
    ProgressCallback,
    ResolvedIngest,
    chunk_scopes_problem,
    chunk_ttl_problem,
    collection_problem,
)
from archon_search.services.ingest_job import INGEST_FAILED_DETAIL, INGEST_LOG_CONTEXT
from archon_search.services.job_status import persist_job_status
from archon_search.services.service_error import (
    INGEST_PATH_NOT_FOUND_PREFIX,
    ServiceError,
    ServiceErrorKind,
    quarantined_error,
)
from archon_search.store import (
    STORE_SCHEMA_VERSION,
    CollectionOwnershipError,
    StoreBusyError,
    StoreQuarantinedError,
    is_valid_collection_name,
)
from archon_search.types import IngestOptions

if TYPE_CHECKING:
    from archon_search._path_safety import IngestPathPolicy
    from archon_search._types import IngestResult
    from archon_search.config import SearchConfig
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.jobs.model import IngestJob
    from archon_search.jobs.store import JobStore
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.authz import AuthIdentity
    from archon_search.services.collection_runtime import (
        CollectionRuntime,
        PendingIngest,
    )
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

_BYTES_PER_MB = 1024 * 1024
_BLANK_PROBE_BYTES = 64 * 1024
_NO_TEXT_DETAIL = "no text to index"
_GLOB_NEEDS_DIRECTORY_DETAIL = "glob_pattern applies to a directory path only"
_NOT_A_FILE_DETAIL = "path is not a file"
_NOT_A_DIRECTORY_DETAIL = "path is not a directory"


class IngestService:
    """The one place of the ingest rules.

    :meth:`submit` needs neither a pipeline nor an embedder cache, and works without a store: there is then no stored
    name to exempt from the new-name rule and no lock to take.
    """

    def __init__(
        self,
        search_store: SearchStore | None,
        config: SearchConfig,
        pipeline: SearchPipeline | None,
        embedder_cache: EmbedderCache | None,
        runtime: CollectionRuntime,
        path_policy: IngestPathPolicy,
        job_store: JobStore | None = None,
    ) -> None:
        self._job_store = job_store
        self._store = search_store
        self._config = config
        self._pipeline = pipeline
        self._embedder_cache = embedder_cache
        self._runtime = runtime
        self._path_policy = path_policy

    async def submit(self, command: IngestCommand, caller: AuthIdentity) -> IngestJob:
        """Check, take an ingest slot and the collection lock, create the job and start its tracked task; return at once.

        A path that is missing passes with ``path_kind`` ``"any"``: the job fails on it.
        """
        resolved = await self._check(command, caller)
        slot = self._runtime.reserve_ingest_slot()
        if slot is None:
            raise ServiceError(ServiceErrorKind.INGEST_BUSY)
        try:
            lock = job = work = None
            if self._store is not None:
                lock = await acquire_collection_lock(self._store, command.collection, caller.namespace)
            try:
                # Again: a delete may have removed the collection an old-style name was stored under.
                await self._require_usable_name(command.collection)
                if self._store is not None:
                    # The job's task writes later, so the refusal comes here, before the job exists.
                    refuse_unwritable_collection(self._store, command.collection)
                job = self._create_job(resolved, caller.namespace)
                pending = self._runtime.run_ingest(
                    JobIngest(job.job_id, caller.namespace, resolved, cancel_if_unstarted=False), lock
                )
                work = _await_ingest(pending)
                self._runtime.start_tracked(slot, work, ingest=pending)
            except BaseException:
                # No task took the ingest over: nothing else would free the lock or end the job.
                if work is not None:
                    work.close()
                if lock is not None:
                    lock.release()
                if job is not None:
                    assert self._job_store is not None
                    persist_job_status(
                        self._job_store,
                        job.job_id,
                        JobStatus.FAILED,
                        context=INGEST_LOG_CONTEXT,
                        error=INGEST_FAILED_DETAIL,
                    )
                raise
            return job
        finally:
            slot.release_unless_attached()

    def _create_job(self, ingest: ResolvedIngest, namespace: str) -> IngestJob:
        assert self._job_store is not None, "submit requires a job store"
        command = ingest.command
        try:
            return self._job_store.create(
                namespace=namespace,
                collection=command.collection,
                path=ingest.resolved_path or "",
                ingest_options=_ingest_options(command),
            )
        except Exception as exc:
            logger.exception("Failed to create the ingest job for collection %s", command.collection)
            raise ServiceError(ServiceErrorKind.JOB_STORE_WRITE_FAILED) from exc

    async def ingest(
        self,
        command: IngestCommand,
        caller: AuthIdentity,
        progress: ProgressCallback | None = None,
        on_writing: Callable[[], None] | None = None,
    ) -> list[ItemResult]:
        """Check, take an ingest slot, register as a writer of the collection and :meth:`run`; return once written.

        The slot and the registration are released however the call ends.  Results of a folder are sorted by path,
        those of documents are in list order.  The first *progress* call that raises or does not return in time ends
        progress for this call, never the ingest.  *on_writing* is called once the slot and the registration are held,
        so a caller can time the write without the wait for them.
        """
        self._require_write_dependencies()
        resolved = await self._check(command, caller)
        slot = self._runtime.reserve_ingest_slot()
        if slot is None:
            raise ServiceError(ServiceErrorKind.INGEST_BUSY)
        try:
            with _store_refusals():
                async with self._store.collection_writer(command.collection, caller.namespace):
                    # Again: a delete may have removed the collection an old-style name was stored under.
                    await self._require_usable_name(command.collection)
                    if on_writing is not None:
                        on_writing()
                    return await self._write(resolved, caller.namespace, progress)
        finally:
            slot.release()

    async def run(
        self,
        ingest: ResolvedIngest,
        namespace: str,
        progress: ProgressCallback | None = None,
        on_file_complete: FileCallback | None = None,
    ) -> list[ItemResult]:
        """Embed with the collection's model and write a checked ingest; the one execution step.

        A path that is gone is refused first; with ``path_kind`` ``"any"`` a collection without a row then gets an
        empty one.  *on_file_complete* is called with each folder file the pipeline finished ``"ok"``.
        """
        self._require_write_dependencies()
        with _store_refusals():
            return await self._write(ingest, namespace, progress, on_file_complete)

    def _require_write_dependencies(self) -> None:
        """A write, unlike :meth:`submit`, cannot do without them."""
        if self._store is None or self._pipeline is None or self._embedder_cache is None:
            raise RuntimeError("an ingest needs the search store, the pipeline and the embedder cache")

    async def _write(
        self,
        ingest: ResolvedIngest,
        namespace: str,
        progress: ProgressCallback | None = None,
        on_file_complete: FileCallback | None = None,
    ) -> list[ItemResult]:
        """:meth:`run`, with the core's refusals left for the caller to map."""
        command = ingest.command
        meta = await self._store.get_collection_meta(command.collection, namespace)
        model = resolve_active_model(meta, self._config)
        options: dict[str, Any] = {
            "namespace": namespace,
            "ingested_by": command.ingested_by,
            "chunk_ttl_seconds": command.chunk_ttl_seconds,
            "chunk_scopes": command.chunk_scopes,
        }
        if command.documents is not None:
            results = await self._pipeline.ingest_documents(
                [{"text": d.text, "source_path": d.source_path} for d in command.documents],
                command.collection,
                embedder=await self._embedder_cache.get_or_load(model),
                **options,
            )
            return [_item_result(result) for result in results]

        assert ingest.resolved_path is not None, "a path ingest is resolved before it is run"
        path = Path(ingest.resolved_path)
        is_file, is_dir = await asyncio.to_thread(_path_kinds, path)
        if not (is_file or is_dir):
            if command.path_kind == "any" and meta is None:
                await self._write_empty_row(command.collection, namespace, model)
            raise _path_not_found(command)
        _require_kind(command, is_file=is_file, is_dir=is_dir)
        options["embedder"] = await self._embedder_cache.get_or_load(model)
        if is_file:
            return [_item_result(await self._pipeline.ingest_file(path, command.collection, **options))]
        return await self._write_folder(path, command, options, progress, on_file_complete)

    async def _write_folder(
        self,
        path: Path,
        command: IngestCommand,
        options: dict[str, Any],
        progress: ProgressCallback | None,
        on_file_complete: FileCallback | None,
    ) -> list[ItemResult]:
        try:
            results = await self._pipeline.ingest_directory(
                path,
                command.collection,
                glob_pattern=command.glob_pattern or INGEST_ALL_FILES_GLOB,
                progress_cb=None if progress is None else _guarded_progress(progress),
                on_file_complete=on_file_complete,
                **options,
            )
        except IngestTooManyFilesError as exc:
            raise ServiceError(ServiceErrorKind.VALIDATION, exc.detail) from exc
        items = []
        for result in results:
            # A blank file found in a folder has no content to skip; the pipeline cannot tell it from one that has.
            blank = _is_empty(result) and await asyncio.to_thread(_is_blank_file, Path(result.source_path))
            items.append(_item_result(result, blank=blank))
        return items

    async def _write_empty_row(self, collection: str, namespace: str, model: str) -> None:
        """Give *collection* an empty row, so it is listed with no documents after its ingest of a missing path failed."""
        # Only while the row is still missing under the collection lock: a concurrent ingest may have created the
        # collection since it was read, and the upsert would reset its row.
        async with self._store.locked_collection_meta(collection, namespace) as current:
            if current is not None:
                return
            # Under the lock, so no claim or reservation made while waiting for it is missed, and outside the
            # ``try``, which only logs: a refused name must fail the ingest with the refusal.
            await self._store.assert_collection_creatable(collection, namespace)
            try:
                await self._store.update_collection_meta(
                    CollectionMeta(
                        name=collection,
                        namespace=namespace,
                        active_embedding_model=model,
                        schema_version=STORE_SCHEMA_VERSION,
                    ),
                    _locked_by_caller=True,
                )
            except Exception:
                logger.warning("could not write the empty row of %r for a missing path", collection, exc_info=True)

    async def _check(self, command: IngestCommand, caller: AuthIdentity) -> ResolvedIngest:
        """Every refusal that needs no slot, in the contract's order; the command with its paths resolved."""
        if problem := collection_problem(command.collection):
            raise ServiceError(ServiceErrorKind.VALIDATION, problem)
        if problem := chunk_ttl_problem(command.chunk_ttl_seconds) or chunk_scopes_problem(command.chunk_scopes):
            raise ServiceError(ServiceErrorKind.INVALID_PARAMETER, problem)
        if problem := _shape_problem(command):
            raise ServiceError(ServiceErrorKind.VALIDATION, problem)
        await self._require_usable_name(command.collection)
        if command.documents is not None:
            documents = _resolve_documents(command.documents)
            self._check_sizes(documents)
            return ResolvedIngest(replace(command, documents=documents))
        assert command.path is not None, "the shape check requires a path or documents"
        try:
            resolved = await asyncio.to_thread(
                validate_ingest_source, command.path, self._path_policy, admin=caller.admin
            )
        except PathUnsafeError as exc:
            raise ServiceError(ServiceErrorKind.PATH_UNSAFE, unsafe_path_detail(exc.reason)) from exc
        if command.glob_pattern is not None:
            try:
                validate_glob_pattern(command.glob_pattern)
            except PathUnsafeError as exc:
                raise ServiceError(ServiceErrorKind.PATH_UNSAFE, unsafe_glob_detail(exc.reason)) from exc
        await asyncio.to_thread(self._check_target, command, resolved)
        return ResolvedIngest(command, str(resolved))

    def _check_target(self, command: IngestCommand, path: Path) -> None:
        """The checks of what *path* names: it exists, is of the asked kind and, a single file, is not too large.

        A missing path passes with ``path_kind`` ``"any"``: :meth:`run` refuses it. Blocking: run it in a thread.
        """
        is_file, is_dir = _path_kinds(path)
        if not (is_file or is_dir):
            if command.path_kind == "any":
                return
            raise _path_not_found(command)
        _require_kind(command, is_file=is_file, is_dir=is_dir)
        if not is_file:
            return
        max_file_mb = self._config.ingest.max_file_mb
        try:
            if not _file_exceeds_limit(path, max_file_mb):
                return
        except OSError:
            return  # The file went away since it was seen: the run reports it.
        try:
            size_mb = math.ceil(os.path.getsize(path) / _BYTES_PER_MB)
        except OSError:
            size_mb = max_file_mb + 1  # Unknown, but known to exceed the limit.
        raise _file_too_large(size_mb, max_file_mb)

    async def _require_usable_name(self, name: str) -> None:
        """Refuse a name nothing can be stored under, and one unfit for a new collection unless it is already taken."""
        if is_valid_collection_name(name):
            try:
                _validate_segment_safe(name, "collection name")
            except ValueError:
                if await self._is_taken(name):
                    return
            else:
                return
        raise ServiceError(ServiceErrorKind.VALIDATION, UNSTORABLE_NAME_DETAIL)

    async def _is_taken(self, name: str) -> bool:
        """Whether a collection is stored under *name* in any letter case, as the store takes names."""
        if self._store is None:
            return False
        if await self._store.collection_owners(name) or name in await self._store.table_names():
            return True
        return await self._store.other_spelling(name) is not None

    def _check_sizes(self, documents: list[IngestDocument]) -> None:
        """``[ingest].max_file_mb`` (0 = off) applies to each document, as it does to each file."""
        max_file_mb = self._config.ingest.max_file_mb
        if max_file_mb <= 0:
            return
        limit = max_file_mb * _BYTES_PER_MB
        for document in documents:
            size = len(document.text.encode("utf-8"))
            if size > limit:
                raise _file_too_large(math.ceil(size / _BYTES_PER_MB), max_file_mb)


@contextmanager
def _store_refusals() -> Iterator[None]:
    """Turn the core's refusals of a write into their ``ServiceError``."""
    try:
        yield
    except CollectionOwnershipError as exc:
        raise ServiceError(ServiceErrorKind.COLLECTION_UNAVAILABLE) from exc
    except StoreQuarantinedError as exc:
        raise quarantined_error() from exc
    except StoreBusyError as exc:
        raise ServiceError(ServiceErrorKind.STORE_BUSY) from exc
    except EmbedderNotReadyError as exc:
        raise ServiceError(ServiceErrorKind.EMBEDDER_NOT_READY) from exc


def _ingest_options(command: IngestCommand) -> IngestOptions | None:
    """The options a ``MaintenanceLoop`` retry of the job re-applies; ``None`` for an ingest of documents, which has no
    path to retry."""
    if command.path is None:
        return None
    return IngestOptions(
        submitted_path=command.path,
        ingested_by=command.ingested_by,
        chunk_ttl_seconds=command.chunk_ttl_seconds,
        chunk_scopes=None if command.chunk_scopes is None else tuple(command.chunk_scopes),
        glob_pattern=command.glob_pattern,
    )


async def _await_ingest(pending: PendingIngest) -> None:
    await pending


def _shape_problem(command: IngestCommand) -> str | None:
    if command.documents is None:
        return None if command.path is not None else "give path or documents"
    if command.path is not None:
        return "give either path or documents, not both"
    if not command.documents:
        return "documents must not be empty"
    if command.glob_pattern is not None:
        return _GLOB_NEEDS_DIRECTORY_DETAIL
    return None


def _resolve_documents(documents: list[IngestDocument]) -> list[IngestDocument]:
    resolved = []
    for index, document in enumerate(documents):
        try:
            source_path = str(validate_ingest_path(document.source_path))
        except PathUnsafeError as exc:
            detail = f"documents[{index}].source_path is unsafe: {exc.reason}"
            raise ServiceError(ServiceErrorKind.PATH_UNSAFE, detail) from exc
        resolved.append(IngestDocument(text=document.text, source_path=source_path))
    return resolved


def _file_too_large(size_mb: int, limit_mb: int) -> ServiceError:
    return ServiceError(
        ServiceErrorKind.FILE_TOO_LARGE, IngestError(file_size_mb=size_mb, limit_mb=limit_mb).message
    )


def _path_kinds(path: Path) -> tuple[bool, bool]:
    """Whether *path* is a file, and whether it is a directory."""
    return path.is_file(), path.is_dir()


def _path_not_found(command: IngestCommand) -> ServiceError:
    return ServiceError(ServiceErrorKind.PATH_NOT_FOUND, f"{INGEST_PATH_NOT_FOUND_PREFIX}: {command.path}")


def _require_kind(command: IngestCommand, *, is_file: bool, is_dir: bool) -> None:
    """Refuse a path that is there but is not what the command can take."""
    if command.glob_pattern is not None and not is_dir:
        problem = _GLOB_NEEDS_DIRECTORY_DETAIL
    elif command.path_kind == "file" and not is_file:
        problem = _NOT_A_FILE_DETAIL
    elif command.path_kind == "directory" and not is_dir:
        problem = _NOT_A_DIRECTORY_DETAIL
    else:
        return
    raise ServiceError(ServiceErrorKind.VALIDATION, problem)


def _guarded_progress(progress: ProgressCallback) -> ProgressCallback:
    """*progress* until it first raises or does not return in time; that is logged once and ends the reporting."""
    live = True

    async def report(done: int, total: int) -> None:
        nonlocal live
        if not live:
            return
        try:
            async with asyncio.timeout(_constants.INGEST_PROGRESS_TIMEOUT_S):
                await progress(done, total)
        except Exception:  # a client that went away or stopped reading never fails or stalls the ingest
            live = False
            logger.warning(
                "ingest progress could not be reported; no more of it is sent for this call", exc_info=True
            )

    return report


def _is_blank_file(path: Path) -> bool:
    """Whether *path* is a regular file, empty or only ASCII whitespace; one that cannot be read is not. Blocking.

    It may have changed since the folder was walked: a link is not followed and a FIFO does not block the open.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            while chunk := os.read(fd, _BLANK_PROBE_BYTES):
                if not chunk.isspace():
                    return False
        finally:
            os.close(fd)
    except OSError:
        return False
    return True


def _is_empty(result: IngestResult) -> bool:
    """Whether the pipeline calls *result* ``"ok"`` with no chunk written."""
    return result.status == "ok" and result.chunks_created == 0


def _item_result(result: IngestResult, *, blank: bool = False) -> ItemResult:
    """A file or document no chunk came out of was not added, whatever the pipeline calls it; a *blank* folder file
    had nothing to add."""
    empty = _is_empty(result) and not blank
    return ItemResult(
        doc_id=result.doc_id,
        source_path=result.source_path,
        status="ok" if result.status == "ok" and not empty else "error",
        chunks_created=result.chunks_created,
        code=result.code,
        error=_NO_TEXT_DETAIL if empty else result.error,
        warnings=result.warnings,
    )
