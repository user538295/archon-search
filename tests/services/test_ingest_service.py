"""``IngestService``: refusal order, zero-chunk items, progress, slot and writer release."""
from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._path_safety import ALLOWED_ROOTS_REQUIRED_DETAIL, IngestPathPolicy
from archon_search._types import IngestResult
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.jobs.model import JobStatus
from archon_search.jobs.store import JobStore
from archon_search.server._ingest_admission import IngestAdmission
from archon_search.services import ingest_service
from archon_search.services.authz import AuthIdentity
from archon_search.services.ingest_command import (
    IngestCommand,
    IngestDocument,
    ItemResult,
    ResolvedIngest,
)
from archon_search.services.ingest_job import INGEST_FAILED_DETAIL
from archon_search.services.ingest_service import IngestService, _is_blank_file
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import STORE_SCHEMA_VERSION
from tests.integration.conftest import make_real_pipeline

_CALLER = AuthIdentity(namespace="default", admin=True)
_BOOL_TTL = "chunk_ttl_seconds must be an integer, not a boolean"
_NAME = (
    "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or "
    "digit; a new name has no '__' and no trailing '_'"
)
_SERVICE_LOGGER = "archon_search.services.ingest_service"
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
    service = IngestService(store, config, pipeline, cache, runtime, IngestPathPolicy())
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


def _path_command(path: object, kind: str = "any", collection: str = "docs", **fields: Any) -> IngestCommand:
    return IngestCommand(collection=collection, ingested_by="mcp", path_kind=kind, path=str(path), **fields)


def _folder(tmp_path: Path, files: dict[str, str]) -> Path:
    folder = tmp_path / "folder"
    folder.mkdir()
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


async def test_pathIngest_refusalOrderAndTexts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world(tmp_path, monkeypatch) as (service, store, _pipeline, runtime, _cache):
        folder = _folder(tmp_path, {"a.md": "alpha", ".env": "SECRET=1"})
        file, big = folder / "a.md", folder / "big.md"
        big.write_text(_OVERSIZED, encoding="utf-8")
        missing = f"{tmp_path}//nope"  # answered as submitted, not as resolved
        not_found = f"path does not exist or is not a file/directory: {missing}"
        glob_kind = "glob_pattern applies to a directory path only"
        kind = ServiceErrorKind
        # Every case also has the later problems it can have; none may reach the slot.
        runtime.limit = 0
        cases: list[tuple[IngestCommand, ServiceErrorKind, str]] = [
            (_path_command("rel", collection="", glob_pattern=".."), kind.VALIDATION, "collection must be non-empty"),
            (_path_command("rel", collection="a__b", glob_pattern=".."), kind.VALIDATION, _NAME),
            (_path_command("rel", glob_pattern=".."), kind.PATH_UNSAFE, "path is unsafe: not_absolute"),
            (_path_command(folder / ".env", "file"), kind.PATH_UNSAFE, "path is unsafe: denied_location"),
            (
                _path_command(missing, "directory", glob_pattern="../*"),
                kind.PATH_UNSAFE,
                "glob_pattern is unsafe: contains_dotdot",
            ),
            (_path_command(file, glob_pattern=" "), kind.PATH_UNSAFE, "glob_pattern is unsafe: glob_empty"),
            (_path_command(missing, "file"), kind.PATH_NOT_FOUND, not_found),
            (_path_command(missing, "directory", glob_pattern="*.md"), kind.PATH_NOT_FOUND, not_found),
            (_path_command(big, "directory", glob_pattern="*.md"), kind.VALIDATION, glob_kind),
            (_path_command(big, glob_pattern="*.md"), kind.VALIDATION, glob_kind),
            # The MCP folder tool's default pattern never turns a wrong kind of path into a pattern refusal.
            (_path_command(big, "directory", glob_pattern="**/*"), kind.VALIDATION, "path is not a directory"),
            (_path_command(folder, "file"), kind.VALIDATION, "path is not a file"),
            (
                _path_command(big, "file"),
                kind.FILE_TOO_LARGE,
                "File size 2 MB exceeds the configured limit of 1 MB (`[ingest].max_file_mb`). Raise the limit in `archon-search.toml` or split the file.",
            ),
        ]
        for command, expected, detail in cases:
            assert await _refusal(service, command) == (expected, detail), (command.path, command.glob_pattern)
        for pattern, reason in (
            ("/*.md", "glob_absolute"),
            ("**/a/**/b/**/c/**/d/**", "glob_too_recursive"),
            ("a" * 257, "glob_too_long"),
            ("a\x00", "nul_byte"),
        ):
            command = _path_command(folder, "directory", glob_pattern=pattern)
            assert await _refusal(service, command) == (kind.PATH_UNSAFE, f"glob_pattern is unsafe: {reason}")
        with pytest.raises(ServiceError) as raised:
            await service.ingest(_path_command(file), AuthIdentity(namespace="default", admin=False))
        assert raised.value.detail == ALLOWED_ROOTS_REQUIRED_DETAIL

        assert (await _refusal(service, _path_command(file)))[0] is kind.INGEST_BUSY
        assert runtime.active == 0
        assert await store.table_names() == []


async def test_pathIngest_missingOrChangedPath_inRun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world(tmp_path, monkeypatch) as (service, store, *_):
        missing = tmp_path / "gone"

        async def refused(command: IngestCommand, path: Path) -> tuple[ServiceErrorKind, str]:
            with pytest.raises(ServiceError) as raised:
                await service.run(ResolvedIngest(command, str(path)), "default")
            return raised.value.kind, raised.value.detail

        # Vanished after the check of a tool that names a kind: nothing is written.
        assert (await refused(_path_command(missing, "file"), missing))[0] is ServiceErrorKind.PATH_NOT_FOUND
        assert await store.get_collection_meta("docs", "default") is None
        # REST: the collection gets an empty row, and the pattern does not change the refusal.
        assert (await refused(_path_command(missing, glob_pattern="*.md"), missing))[0] is (
            ServiceErrorKind.PATH_NOT_FOUND
        )
        assert await store.get_collection_meta("docs", "default") is not None
        file = tmp_path / "a.md"
        file.write_text("alpha", encoding="utf-8")
        assert await refused(_path_command(file, glob_pattern="*.md"), file) == (
            ServiceErrorKind.VALIDATION,
            "glob_pattern applies to a directory path only",
        )


async def test_zeroChunkFolderFile_blankStaysOk_nonBlankIsError(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _world(tmp_path, monkeypatch) as (service, *_):
        # A no-break space is nothing to chunk, and still content: not ASCII whitespace.
        folder = _folder(tmp_path, {"blank.md": " \n\t\r\n", "empty.md": "", "full.md": "alpha", "nbsp.md": "\u00a0\n"})
        completed: list[str] = []
        resolved = ResolvedIngest(_path_command(folder), str(folder.resolve()))
        results = await service.run(resolved, "default", on_file_complete=lambda p: completed.append(p.name))
        assert [(Path(r.source_path).name, r.status, r.error, r.chunks_created > 0) for r in results] == [
            ("blank.md", "ok", None, False),
            ("empty.md", "ok", None, False),
            ("full.md", "ok", None, True),
            ("nbsp.md", "error", "no text to index", False),
        ]
        assert completed == ["blank.md", "empty.md", "full.md", "nbsp.md"]
        # Named directly, a blank file is what the caller asked to load.
        (blank,) = await service.ingest(_path_command(folder / "blank.md", "file"), _CALLER)
        assert (blank.status, blank.error) == ("error", "no text to index")


@pytest.mark.parametrize("failure", ["raises", "stalls"])
async def test_progress_raisingOrStalled_endsProgressNotIngest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    monkeypatch.setattr("archon_search.constants.INGEST_PROGRESS_TIMEOUT_S", 0.01)
    async with _world(tmp_path, monkeypatch) as (service, *_):
        folder = _folder(tmp_path, {"a.md": "alpha", "b.md": "beta", "c.md": "gamma"})
        calls: list[tuple[int, int]] = []

        async def broken(done: int, total: int) -> None:
            calls.append((done, total))
            if failure == "stalls":
                await asyncio.Event().wait()
            raise ConnectionError("client went away")

        results = await service.ingest(_path_command(folder, "directory"), _CALLER, broken)
        assert [r.status for r in results] == ["ok", "ok", "ok"]
        assert calls == [(1, 3)]
        assert [r.message for r in caplog.records if r.name == _SERVICE_LOGGER] == [
            "ingest progress could not be reported; no more of it is sent for this call"
        ]


async def test_progress_reportsEveryFileOfTheFolder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world(tmp_path, monkeypatch) as (service, *_):
        folder = _folder(tmp_path, {"a.md": "alpha", "b.md": "beta", "c.md": "gamma"})
        calls: list[tuple[int, int]] = []

        async def progress(done: int, total: int) -> None:
            calls.append((done, total))

        await service.ingest(_path_command(folder, "directory"), _CALLER, progress)
        assert calls == [(1, 3), (2, 3), (3, 3)]


def test_blankProbe_onlyARegularFileItselfCanBeBlank(tmp_path: Path) -> None:
    blank, link, fifo = tmp_path / "blank.md", tmp_path / "link.md", tmp_path / "fifo.md"
    blank.write_text(" \n", encoding="utf-8")
    link.symlink_to(blank)
    os.mkfifo(fifo)  # a blocking open of it would hang: nobody writes
    assert _is_blank_file(blank)
    assert not any(map(_is_blank_file, (link, fifo, tmp_path, tmp_path / "gone")))


async def test_pathIngest_fileAndPattern_loadWhatIsNamed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world(tmp_path, monkeypatch) as (service, *_):
        folder = _folder(tmp_path, {"a.md": "alpha", "b.txt": "beta"})
        (one,) = await service.ingest(_path_command(folder / "b.txt", "file"), _CALLER)
        assert (one.status, one.source_path) == ("ok", str((folder / "b.txt").resolve()))
        matched = await service.ingest(_path_command(folder, glob_pattern="*.md"), _CALLER)
        assert [Path(r.source_path).name for r in matched] == ["a.md"]


@pytest.mark.parametrize(("kind", "method"), [("file", "ingest_file"), ("directory", "ingest_directory")])
async def test_pathIngest_pipelineReadsTheValidatedPath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, method: str
) -> None:
    """The pipeline is handed what ``validate_ingest_source`` resolved, not the path as the caller gave it."""
    validated = tmp_path / "validated"
    if kind == "file":
        validated.write_text("text")
    else:
        validated.mkdir()
    async with _world(tmp_path, monkeypatch) as (service, _, pipeline, _, _):
        write = AsyncMock(return_value=IngestResult(doc_id="d", chunks_created=1, status="ok") if kind == "file" else [])
        monkeypatch.setattr(pipeline, method, write)
        monkeypatch.setattr(ingest_service, "validate_ingest_source", lambda *args, **kwargs: validated)

        await service.ingest(
            IngestCommand(collection="docs", ingested_by="mcp", path_kind=kind, path=str(tmp_path / "asked")), _CALLER
        )

        assert write.await_args.args[0] == validated



@pytest.mark.parametrize("failing", ["run_ingest", "start_tracked"])
async def test_submit_taskNotStarted_releasesLockAndSlot_failsJob(tmp_path: Path, failing: str) -> None:
    runtime = _Runtime()
    started: list[Any] = []

    async def pending() -> None:
        pass

    def run_ingest(*_args: Any) -> Any:
        return started.append(pending()) or started[-1]

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no task")

    runtime.run_ingest, runtime.start_tracked = run_ingest, refuse  # type: ignore[attr-defined]
    if failing == "run_ingest":
        runtime.run_ingest = refuse  # type: ignore[attr-defined]
    lock = asyncio.Lock()
    store = MagicMock()
    store.assert_collection_access = AsyncMock()
    store.lock_for.return_value = lock
    job_store = JobStore(path=tmp_path / "jobs.json")
    service = IngestService(store, SearchConfig(), None, None, runtime, IngestPathPolicy(), job_store)

    with pytest.raises(RuntimeError, match="no task"):
        await service.submit(_command(documents=[_doc(tmp_path)]), _CALLER)

    [job] = job_store.list()
    assert (job.status, job.error) == (JobStatus.FAILED, INGEST_FAILED_DETAIL)
    assert not lock.locked() and runtime.active == 0
    for coroutine in started:
        coroutine.close()


async def test_write_withoutStoreOrPipeline_raisesBeforeTakingASlot(tmp_path: Path) -> None:
    runtime = _Runtime()
    service = IngestService(None, SearchConfig(), None, None, runtime, IngestPathPolicy())
    command = _command(documents=[_doc(tmp_path)])
    for write in (service.ingest(command, _CALLER), service.run(ResolvedIngest(command), "default")):
        with pytest.raises(RuntimeError, match="needs the search store"):
            await write
    assert runtime.active == 0
