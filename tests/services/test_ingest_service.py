"""``IngestService.ingest`` for prepared text: refusal order, zero-chunk items, slot and writer release."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.server._ingest_admission import IngestAdmission
from archon_search.services.authz import AuthIdentity
from archon_search.services.ingest_command import (
    IngestCommand,
    IngestDocument,
    ItemResult,
)
from archon_search.services.ingest_service import IngestService
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import STORE_SCHEMA_VERSION
from tests.integration.conftest import make_real_pipeline

_CALLER = AuthIdentity(namespace="default", admin=True)
_BOOL_TTL = "chunk_ttl_seconds must be an integer, not a boolean"
_NAME = (
    "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or "
    "digit; a new name has no '__' and no trailing '_'"
)
_MAX_FILE_MB = 1
_OVERSIZED = "x" * (_MAX_FILE_MB * 1024 * 1024 + 1)


class _Runtime:
    def __init__(self, limit: int = 1) -> None:
        self.admission = IngestAdmission()
        self.limit = limit

    def reserve_ingest_slot(self) -> Any:
        return self.admission.reserve(self.limit)

    @property
    def active(self) -> int:
        return self.admission._active


class _Cache:
    def __init__(self, embedder: Any, error: Exception | None = None) -> None:
        self.embedder = embedder
        self.error = error

    async def get_or_load(self, model: str) -> Any:
        if self.error is not None:
            raise self.error
        return self.embedder


@asynccontextmanager
async def _world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, limit: int = 1
) -> AsyncIterator[tuple[IngestService, Any, Any, _Runtime, _Cache]]:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    runtime = _Runtime(limit)
    cache = _Cache(pipeline.global_embedder)
    config = SearchConfig()
    config.ingest.max_file_mb = _MAX_FILE_MB
    service = IngestService(store, config, pipeline, cache, runtime)
    try:
        yield service, store, pipeline, runtime, cache
    finally:
        await store.disconnect()


def _doc(tmp_path: Path, text: str = "alpha beta gamma", name: str = "a.md") -> IngestDocument:
    return IngestDocument(text=text, source_path=str(tmp_path / name))


def _command(collection: str = "docs", **fields: Any) -> IngestCommand:
    return IngestCommand(collection=collection, ingested_by="mcp", path_kind="any", **fields)


async def _refusal(service: IngestService, command: IngestCommand) -> tuple[ServiceErrorKind, str]:
    with pytest.raises(ServiceError) as raised:
        await service.ingest(command, _CALLER)
    return raised.value.kind, raised.value.detail


async def _own(store: Any, name: str, namespace: str) -> None:
    await store.update_collection_meta(
        CollectionMeta(name=name, namespace=namespace, schema_version=STORE_SCHEMA_VERSION)
    )


async def test_textIngest_refusalOrder_changesNothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world(tmp_path, monkeypatch) as (service, store, _pipeline, runtime, _cache):
        good, unsafe = _doc(tmp_path), IngestDocument(text="t", source_path="relative.md")
        big = _doc(tmp_path, _OVERSIZED)
        await _own(store, "theirs", "other")
        kind = ServiceErrorKind
        # Each row has every later problem too, so the earlier check must win; none may reach the slot.
        runtime.limit = 0
        cases: list[tuple[IngestCommand, ServiceErrorKind, str]] = [
            (_command("", chunk_ttl_seconds=0), kind.VALIDATION, "collection must be non-empty"),
            (
                _command("a__b", chunk_ttl_seconds=True, chunk_scopes=[""]),
                kind.INVALID_PARAMETER,
                _BOOL_TTL,
            ),
            (
                _command("a__b", chunk_ttl_seconds=0),
                kind.INVALID_PARAMETER,
                "chunk_ttl_seconds must be in [1, 2147483647], got 0",
            ),
            (
                _command("a__b", chunk_scopes=["s"] * 101),
                kind.INVALID_PARAMETER,
                "chunk_scopes must have at most 100 items, got 101",
            ),
            (
                _command("a__b", chunk_scopes=["x" * 256]),
                kind.INVALID_PARAMETER,
                "each scope string must be 1–255 chars; got 256",
            ),
            (
                _command("a__b", path="/x", documents=[unsafe]),
                kind.VALIDATION,
                "give either path or documents, not both",
            ),
            (_command("a__b"), kind.VALIDATION, "give path or documents"),
            (_command("a__b", documents=[]), kind.VALIDATION, "documents must not be empty"),
            (
                _command("a__b", documents=[unsafe], glob_pattern="*.md"),
                kind.VALIDATION,
                "glob_pattern applies to a directory path only",
            ),
            (_command("a__b", documents=[unsafe]), kind.VALIDATION, _NAME),
            (_command("new_", documents=[unsafe]), kind.VALIDATION, _NAME),
            (_command("no space", documents=[unsafe]), kind.VALIDATION, _NAME),
            (
                _command(documents=[good, unsafe, big]),
                kind.PATH_UNSAFE,
                "documents[1].source_path is unsafe: not_absolute",
            ),
            (
                _command(documents=[good, big]),
                kind.FILE_TOO_LARGE,
                "File size 2 MB exceeds the configured limit of 1 MB (`[ingest].max_file_mb`). Raise the limit in `archon-search.toml` or split the file.",
            ),
        ]
        for command, expected, detail in cases:
            assert await _refusal(service, command) == (expected, detail), command.collection

        assert (await _refusal(service, _command("theirs", documents=[good])))[0] is kind.INGEST_BUSY
        runtime.limit = 1
        assert await _refusal(service, _command("theirs", documents=[good])) == (
            kind.COLLECTION_UNAVAILABLE,
            "collection name is not available to this namespace",
        )

        assert runtime.active == 0
        assert await store.table_names() == ["_archon_collection_meta"]
        assert [meta.name for meta in await store.get_all_collections_meta()] == ["theirs"]


async def test_textIngest_storedUnderscoreName_stillLoads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world(tmp_path, monkeypatch) as (service, store, *_):
        await _own(store, "a__b", "default")
        results = await service.ingest(_command("a__b", documents=[_doc(tmp_path)]), _CALLER)
        assert [r.status for r in results] == ["ok"]


@pytest.mark.parametrize("stored", ["a__b", "A__B"])
async def test_textIngest_oldStyleNameDeletedBeforeWriter_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    async with _world(tmp_path, monkeypatch) as (service, store, _pipeline, runtime, _cache):
        await _own(store, stored, "default")
        writer = store.collection_writer

        @asynccontextmanager
        async def _after_delete(name: str, namespace: str | None) -> AsyncIterator[None]:
            await store.delete_collection_meta(stored, "default")
            async with writer(name, namespace):
                yield

        monkeypatch.setattr(store, "collection_writer", _after_delete)
        # Another spelling of the stored name passes the first check too: it is taken, not new.
        assert await _refusal(service, _command("a__b", documents=[_doc(tmp_path)])) == (
            ServiceErrorKind.VALIDATION,
            _NAME,
        )
        assert runtime.active == 0 and not store.has_active_writer("a__b")
        assert "a__b" not in await store.table_names()


async def test_textIngest_writerRegistrationTimeout_storeBusy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _world(tmp_path, monkeypatch) as (service, store, _pipeline, runtime, _cache):
        monkeypatch.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", 0.01)
        lock = store.lock_for("docs")
        await lock.acquire()
        try:
            refused = await _refusal(service, _command(documents=[_doc(tmp_path)]))
        finally:
            lock.release()
        assert refused == (ServiceErrorKind.STORE_BUSY, "collection is busy with another write; retry later")
        assert runtime.active == 0 and not store.has_active_writer("docs")


async def test_textIngest_zeroChunkDocument_listedAsError(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world(tmp_path, monkeypatch) as (service, *_):
        documents = [_doc(tmp_path, "", "empty.md"), _doc(tmp_path, " \n\t ", "blank.md"), _doc(tmp_path)]
        empty, blank, full = await service.ingest(_command(documents=documents), _CALLER)
        assert (empty.status, empty.code, empty.doc_id) == ("error", "invalid_document", "")
        assert blank == ItemResult(
            doc_id=blank.doc_id,
            source_path=str((tmp_path / "blank.md").resolve()),
            status="error",
            chunks_created=0,
            error="no text to index",
        )
        assert blank.doc_id
        assert (full.status, full.error) == ("ok", None)
        assert full.chunks_created > 0


async def test_textIngest_slotAndWriterReleasedOnEveryExit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _world(tmp_path, monkeypatch) as (service, store, pipeline, runtime, cache):
        command = _command(documents=[_doc(tmp_path)])

        def released() -> bool:
            return runtime.active == 0 and not store.has_active_writer("docs") and not store.has_active_writer("theirs")

        assert [r.status for r in await service.ingest(command, _CALLER)] == ["ok"]
        assert released()

        await _own(store, "theirs", "other")
        assert (await _refusal(service, _command("theirs", documents=[_doc(tmp_path)])))[0] is (
            ServiceErrorKind.COLLECTION_UNAVAILABLE
        )
        assert released()

        cache.error = EmbedderNotReadyError("model")
        assert (await _refusal(service, command))[0] is ServiceErrorKind.EMBEDDER_NOT_READY
        assert released()

        cache.error = None

        async def _boom(*args: Any, **kwargs: Any) -> list[Any]:
            assert runtime.active == 1 and store.has_active_writer("docs")
            raise RuntimeError("boom")

        monkeypatch.setattr(pipeline, "ingest_documents", _boom)
        with pytest.raises(RuntimeError, match="boom"):
            await service.ingest(command, _CALLER)
        assert released()
