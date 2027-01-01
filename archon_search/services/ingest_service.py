"""The ingest use case: the checks of a request, and the one execution step that calls the pipeline.

Nothing is written, and no slot is held, after a refusal.  Every failure the interfaces render is a
:class:`~archon_search.services.service_error.ServiceError`; any other exception propagates.
"""
from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

from archon_search._path_safety import PathUnsafeError, validate_ingest_path
from archon_search._types import IngestError
from archon_search.config import resolve_active_model
from archon_search.constants import _validate_segment_safe
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.services.collections_service import UNSTORABLE_NAME_DETAIL
from archon_search.services.ingest_command import (
    IngestCommand,
    IngestDocument,
    ItemResult,
    ResolvedIngest,
    chunk_scopes_problem,
    chunk_ttl_problem,
    collection_problem,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import (
    CollectionOwnershipError,
    StoreBusyError,
    is_valid_collection_name,
)

if TYPE_CHECKING:
    from archon_search._types import IngestResult
    from archon_search.config import SearchConfig
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.authz import AuthIdentity
    from archon_search.services.collection_runtime import CollectionRuntime
    from archon_search.store import SearchStore

_BYTES_PER_MB = 1024 * 1024
_NO_TEXT_DETAIL = "no text to index"


class IngestService:
    """The one place of the ingest rules."""

    def __init__(
        self,
        search_store: SearchStore,
        config: SearchConfig,
        pipeline: SearchPipeline,
        embedder_cache: EmbedderCache,
        runtime: CollectionRuntime,
    ) -> None:
        self._store = search_store
        self._config = config
        self._pipeline = pipeline
        self._embedder_cache = embedder_cache
        self._runtime = runtime

    async def ingest(self, command: IngestCommand, caller: AuthIdentity) -> list[ItemResult]:
        """Check, take an ingest slot, register as a writer of the collection and :meth:`run`; return once written.

        The slot and the registration are released however the call ends.  Results are in list order.
        """
        resolved = await self._check(command)
        slot = self._runtime.reserve_ingest_slot()
        if slot is None:
            raise ServiceError(ServiceErrorKind.INGEST_BUSY)
        try:
            with _store_refusals():
                async with self._store.collection_writer(command.collection, caller.namespace):
                    # Again: a delete may have removed the collection an old-style name was stored under.
                    await self._require_usable_name(command.collection)
                    return await self._write(resolved, caller.namespace)
        finally:
            slot.release()

    async def run(self, ingest: ResolvedIngest, namespace: str) -> list[ItemResult]:
        """Embed with the collection's model and write a checked ingest; the one execution step."""
        with _store_refusals():
            return await self._write(ingest, namespace)

    async def _write(self, ingest: ResolvedIngest, namespace: str) -> list[ItemResult]:
        """:meth:`run`, with the core's refusals left for the caller to map."""
        command = ingest.command
        assert command.documents is not None, "only an ingest of documents is run here"
        meta = await self._store.get_collection_meta(command.collection, namespace)
        embedder = await self._embedder_cache.get_or_load(resolve_active_model(meta, self._config))
        results = await self._pipeline.ingest_documents(
            [{"text": d.text, "source_path": d.source_path} for d in command.documents],
            command.collection,
            embedder=embedder,
            namespace=namespace,
            ingested_by=command.ingested_by,
            chunk_ttl_seconds=command.chunk_ttl_seconds,
            chunk_scopes=command.chunk_scopes,
        )
        return [_item_result(result) for result in results]

    async def _check(self, command: IngestCommand) -> ResolvedIngest:
        """Every refusal that needs no slot, in the contract's order; the command with its paths resolved."""
        if problem := collection_problem(command.collection):
            raise ServiceError(ServiceErrorKind.VALIDATION, problem)
        if problem := chunk_ttl_problem(command.chunk_ttl_seconds) or chunk_scopes_problem(command.chunk_scopes):
            raise ServiceError(ServiceErrorKind.INVALID_PARAMETER, problem)
        if problem := _shape_problem(command):
            raise ServiceError(ServiceErrorKind.VALIDATION, problem)
        await self._require_usable_name(command.collection)
        if command.documents is None:
            return ResolvedIngest(command)
        documents = _resolve_documents(command.documents)
        self._check_sizes(documents)
        return ResolvedIngest(replace(command, documents=documents))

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
                error = IngestError(file_size_mb=math.ceil(size / _BYTES_PER_MB), limit_mb=max_file_mb)
                raise ServiceError(ServiceErrorKind.FILE_TOO_LARGE, error.message)


@contextmanager
def _store_refusals() -> Iterator[None]:
    """Turn the core's refusals of a write into their ``ServiceError``."""
    try:
        yield
    except CollectionOwnershipError as exc:
        raise ServiceError(ServiceErrorKind.COLLECTION_UNAVAILABLE) from exc
    except StoreBusyError as exc:
        raise ServiceError(ServiceErrorKind.STORE_BUSY) from exc
    except EmbedderNotReadyError as exc:
        raise ServiceError(ServiceErrorKind.EMBEDDER_NOT_READY) from exc


def _shape_problem(command: IngestCommand) -> str | None:
    if command.documents is None:
        return None if command.path is not None else "give path or documents"
    if command.path is not None:
        return "give either path or documents, not both"
    if not command.documents:
        return "documents must not be empty"
    if command.glob_pattern is not None:
        return "glob_pattern applies to a directory path only"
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


def _item_result(result: IngestResult) -> ItemResult:
    """A document no chunk came out of was not added, whatever the pipeline calls it."""
    empty = result.status == "ok" and result.chunks_created == 0
    return ItemResult(
        doc_id=result.doc_id,
        source_path=result.source_path,
        status="ok" if result.status == "ok" and not empty else "error",
        chunks_created=result.chunks_created,
        code=result.code,
        error=_NO_TEXT_DETAIL if empty else result.error,
        warnings=result.warnings,
    )
