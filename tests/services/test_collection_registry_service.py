"""``CollectionRegistryService``: the rules of removing (roadmap S14) and adding (S15) a collection, over a real store."""
from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import inspect
import json
import logging
import tomllib
from collections.abc import AsyncIterator, Callable, Coroutine, Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from archon_search import constants
from archon_search._types import ChunkRecord
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.ingest_path_policy import IngestPathPolicy
from archon_search.jobs.store import JobStatus, JobStore
from archon_search.model_specs import EMBEDDER_SPECS
from archon_search.progress import (
    CollectionProgress,
    IndexingStateStore,
    IndexingStatus,
)
from archon_search.server._ingest_admission import IngestAdmission
from archon_search.services import collection_registry_service
from archon_search.services.authz import AuthIdentity
from archon_search.services.collection_registry_service import (
    CollectionAddCommand,
    CollectionDeleteCommand,
    CollectionDeleteOutcome,
    CollectionRegistryService,
)
from archon_search.services.collection_runtime import (
    IngestOutcome,
    IngestSlot,
    JobIngest,
    PendingIngest,
)
from archon_search.services.container import (
    build_collection_registry_service_from_state,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import CollectionOwnershipError, SearchStore
from archon_search.sync import record_folder_names
from archon_search.types import IngestJob
from tests._parked_lock import parked_waiters, reaping

_DIM = 4
_ADMIN = AuthIdentity(namespace="default", admin=True)
_USER = AuthIdentity(namespace="default", admin=False)
_OTHER_ADMIN = AuthIdentity(namespace="other", admin=True)
_OTHER_USER = AuthIdentity(namespace="other", admin=False)


@dataclass
class _Server:
    """The real collaborators of the service, over ``tmp_path``."""

    root: Path
    config: SearchConfig
    store: SearchStore
    state_store: IndexingStateStore
    job_store: JobStore
    config_path: Path
    runtime: _Runtime = field(default_factory=lambda: _Runtime())
    sync: _Sync = field(default_factory=lambda: _Sync())

    @property
    def service(self) -> CollectionRegistryService:
        return build_collection_registry_service_from_state(
            SimpleNamespace(
                search_store=self.store,
                config=self.config,
                state_store=self.state_store,
                job_store=self.job_store,
                config_path=self.config_path,
                ingest_path_policy=IngestPathPolicy(),
                collection_runtime=self.runtime,
                collection_sync=self.sync,
            )
        )

    def folder(self, name: str) -> str:
        path = self.root / "folders" / name
        path.mkdir(parents=True, exist_ok=True)
        return str(path.resolve())

    async def delete(self, name: str, caller: AuthIdentity) -> CollectionDeleteOutcome | None:
        return await self.service.delete(CollectionDeleteCommand(name), caller)

    async def refusal(self, name: str, caller: AuthIdentity) -> ServiceError:
        with pytest.raises(ServiceError) as raised:
            await self.delete(name, caller)
        return raised.value

    async def seed_table(self, name: str, namespace: str = "default", *, row: bool = True) -> None:
        """A chunk table holding one chunk under *name*; without *row* the metadata row is taken away again."""
        doc_id = hashlib.sha256(name.encode()).hexdigest()
        chunk = ChunkRecord(
            doc_id=doc_id,
            chunk_id=f"{doc_id}-000000",
            text="hello",
            vector=[0.0] * _DIM,
            source_path=str(self.root / f"{name}.md"),
            indexed_at=datetime.now(UTC).isoformat(),
            ingested_by="cli",
            file_type="md",
        )
        await self.store.ensure_collection(name, _DIM, namespace=namespace)
        await self.store.ingest_chunks(name, [chunk], namespace=namespace, embedding_model="m")
        await self.seed_row(name, namespace)
        if not row:
            await self.store.delete_collection_meta(name, namespace)

    async def seed_row(self, name: str, namespace: str = "default") -> None:
        await self.store.update_collection_meta(
            CollectionMeta(name=name, namespace=namespace, active_embedding_model="m")
        )

    async def has_table(self, name: str) -> bool:
        return await self.store.get_stored_vector_dimension(name, namespace="default") is not None

    async def has_row(self, name: str) -> bool:
        return await self.store.get_collection_meta(name, namespace="default") is not None

    def lists(self) -> tuple[list[str], list[str]]:
        return list(self.config.collections), list(self.config.pinned_collections)

    def names_record(self) -> dict[str, str]:
        path = Path(self.config.db_path) / "folder_names.json"
        return json.loads(path.read_text()) if path.exists() else {}


@pytest.fixture
async def server(tmp_path: Path) -> AsyncIterator[_Server]:
    config = SearchConfig()
    config.db_path = str(tmp_path / "db")
    config.collections = []
    config.pinned_collections = []
    store = SearchStore(config.db_path)
    await store.connect()
    try:
        yield _Server(
            root=tmp_path,
            config=config,
            store=store,
            state_store=IndexingStateStore(Path(config.db_path)),
            job_store=JobStore(tmp_path / "jobs.json"),
            config_path=tmp_path / "archon-search.toml",
        )
    finally:
        await store.disconnect()


async def _parked(lock: asyncio.Lock, deletion: asyncio.Task[Any]) -> None:
    """Wait until *deletion* waits on *lock*. Bounded by time, not loop turns: it reads the real store first."""
    async with asyncio.timeout(10):
        while not parked_waiters(lock):
            assert not deletion.done(), deletion
            await asyncio.sleep(0.001)


def _saved_folders(server: _Server) -> list[str]:
    return tomllib.loads(server.config_path.read_text())["collections"]["collections"]


def _fail_once(monkeypatch: pytest.MonkeyPatch, target: Any, attribute: str) -> None:
    """Make the next call of ``target.attribute`` raise; later calls reach the real one."""
    real = getattr(target, attribute)
    failed: list[bool] = []

    def fail(*args: Any, **kwargs: Any) -> Any:
        if not failed:
            failed.append(True)
            raise OSError("/secret/store/path")
        return real(*args, **kwargs)

    monkeypatch.setattr(target, attribute, fail)


async def test_delete_refusalOrder(server: _Server) -> None:
    """Not visible before pinned-only before admin, also for a configured folder with nothing indexed."""
    server.config.pinned_collections = [server.folder("pinned"), server.folder("both")]
    server.config.collections = [server.folder("listed"), server.folder("both")]
    await server.seed_table("own")
    before = server.lists()

    for caller in (_OTHER_USER, _OTHER_ADMIN):
        for name in ("pinned", "listed", "both", "own"):
            assert await server.delete(name, caller) is None, (name, caller)
    assert await server.delete("unknown", _ADMIN) is None

    for caller in (_USER, _ADMIN):
        refused = await server.refusal("pinned", caller)
        assert (refused.kind, refused.code, refused.detail) == (
            ServiceErrorKind.COLLECTION_CONFLICT,
            "conflict",
            "Collection 'pinned' is pinned-only; remove it from 'pinned_collections' in config before deleting.",
        )
    for name in ("listed", "both"):
        refused = await server.refusal(name, _USER)
        assert (refused.kind, refused.code, refused.detail) == (
            ServiceErrorKind.ADMIN_REQUIRED,
            "forbidden",
            "this operation requires an admin API key",
        )
    assert server.lists() == before
    assert not server.config_path.exists()

    assert await server.delete("listed", _ADMIN) == CollectionDeleteOutcome(name="listed", deleted=True)
    assert await server.delete("own", _USER) == CollectionDeleteOutcome(name="own", deleted=True)
    assert not await server.has_table("own")
    assert not await server.has_row("own")


@pytest.mark.parametrize(
    ("moves_to", "kind"),
    [("collections", ServiceErrorKind.ADMIN_REQUIRED), ("pinned_collections", ServiceErrorKind.COLLECTION_CONFLICT),
     ("other_namespace", None)],
)
async def test_delete_rulesReappliedUnderLock(server: _Server, moves_to: str, kind: ServiceErrorKind | None) -> None:
    """The folder moves onto a list (or another namespace stores the name) between the check and the lock."""
    folder = server.folder("docs")
    if moves_to == "other_namespace":
        server.config.collections = [folder]
        caller = _ADMIN
    else:
        await server.seed_table("docs")
        caller = _USER
    lock = server.store.lock_for("docs")
    await lock.acquire()
    deletion = asyncio.create_task(server.delete("docs", caller))
    async with reaping({deletion}):
        await _parked(lock, deletion)
        if moves_to == "other_namespace":
            # A direct write: ``update_collection_meta`` would wait for the lock this test holds.
            await server.store.update_collection_meta(
                CollectionMeta(name="docs", namespace="other", active_embedding_model="m"), _locked_by_caller=True
            )
        else:
            setattr(server.config, moves_to, [folder])
        lock.release()
        if kind is None:
            assert await deletion is None
        else:
            with pytest.raises(ServiceError) as raised:
                await deletion
            assert raised.value.kind is kind
    assert not server.config_path.exists()
    assert not lock.locked()
    if kind is None:
        assert "docs" not in server.store._collection_locks
    if moves_to != "other_namespace":
        assert await server.has_table("docs")
        assert await server.has_row("docs")


@pytest.mark.parametrize(
    ("failing", "kind", "code", "left_listed", "left_table"),
    [
        ("save_config", ServiceErrorKind.CONFIG_PERSIST_FAILED, "config_persist_failed", True, True),
        ("drop_collection", ServiceErrorKind.COLLECTION_DROP_FAILED, "collection_drop_failed", True, True),
        ("delete_collection_meta", ServiceErrorKind.COLLECTION_DROP_FAILED, "collection_drop_failed", False, False),
    ],
)
async def test_delete_partialFailureThenRepeat(
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
    kind: ServiceErrorKind,
    code: str,
    left_listed: bool,
    left_table: bool,
) -> None:
    """Config save, table drop and row delete each fail once and the repeat finishes."""
    folder = server.folder("docs")
    server.config.collections = [folder]
    record_folder_names(server.config.db_path, {folder: "docs"})
    await server.seed_table("docs")
    server.state_store.update_collection("docs", CollectionProgress(status=IndexingStatus.DONE))
    target = collection_registry_service if failing == "save_config" else server.store
    _fail_once(monkeypatch, target, failing)

    refused = await server.refusal("docs", _ADMIN)

    assert (refused.kind, refused.code) == (kind, code)
    assert "/secret" not in refused.detail
    assert server.config.collections == ([folder] if left_listed else [])
    # Unwatched only once the delete left the folder removed.
    assert server.runtime.calls == ([] if left_listed else [("unwatch", "docs")])
    if failing != "save_config":
        assert _saved_folders(server) == server.config.collections
    assert (folder in server.names_record()) is left_listed
    assert await server.has_table("docs") is left_table
    assert await server.has_row("docs")
    assert "docs" in server.state_store.read().collections
    assert not server.store.lock_for("docs").locked()

    assert await server.delete("docs", _ADMIN) == CollectionDeleteOutcome(name="docs", deleted=True)

    assert server.config.collections == []
    assert _saved_folders(server) == []
    assert folder not in server.names_record()
    assert not await server.has_table("docs")
    assert not await server.has_row("docs")
    assert "docs" not in server.state_store.read().collections
    assert "docs" not in server.store._collection_locks


@pytest.mark.parametrize("failing_read", [1, 2], ids=["before-the-lock", "under-the-lock"])
async def test_delete_unreadableMetadata_changesNothing(
    server: _Server, monkeypatch: pytest.MonkeyPatch, failing_read: int
) -> None:
    folder = server.folder("docs")
    server.config.collections = [folder]
    await server.seed_table("docs")
    real = server.store.get_collection_meta
    reads: list[str] = []

    async def read(name: str, namespace: str = "default") -> CollectionMeta | None:
        reads.append(name)
        if len(reads) == failing_read:
            raise OSError("/secret/store/path")
        return await real(name, namespace=namespace)

    monkeypatch.setattr(server.store, "get_collection_meta", read)

    refused = await server.refusal("docs", _ADMIN)

    assert (refused.kind, refused.code) == (ServiceErrorKind.METADATA_STORE_ERROR, "metadata_store_error")
    assert server.config.collections == [folder]
    assert not server.config_path.exists()
    assert await server.has_table("docs")
    assert not server.store.lock_for("docs").locked()


async def test_delete_listedFolderWithoutRow(server: _Server) -> None:
    """``default`` removes the table and the list entry; another namespace gets "not found"."""
    folder = server.folder("docs")
    server.config.collections = [folder]
    await server.seed_table("docs", row=False)

    assert await server.delete("docs", _OTHER_ADMIN) is None
    assert server.config.collections == [folder]
    assert await server.has_table("docs")

    assert await server.delete("docs", _ADMIN) == CollectionDeleteOutcome(name="docs", deleted=True)
    assert server.config.collections == []
    assert not await server.has_table("docs")
    assert "docs" not in server.store._collection_locks


@pytest.mark.parametrize(
    ("busy", "code", "detail"),
    [
        ("own_job", "store_busy", "job {job_id} is in progress; retry after it completes"),
        ("foreign_job", "store_busy", "a job is in progress on this collection; retry after it completes"),
        (
            "writer",
            "store_busy",
            "an MCP ingest or a collection sync is in progress on this collection; retry after it completes",
        ),
        ("lock", "store_busy", "collection is busy with another write; retry later"),
    ],
)
async def test_delete_busy_changesNothing(
    server: _Server, monkeypatch: pytest.MonkeyPatch, busy: str, code: str, detail: str
) -> None:
    folder = server.folder("docs")
    server.config.collections = [folder]
    await server.seed_table("docs")
    job_id = ""
    real_timeout = constants.INGEST_LOCK_TIMEOUT_S
    async with contextlib.AsyncExitStack() as held:
        if busy == "writer":
            await held.enter_async_context(server.store.collection_writer("docs"))
        elif busy == "lock":
            monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", 0.01)
            await held.enter_async_context(server.store.locked_collection("docs"))
        else:
            namespace = "default" if busy == "own_job" else "other"
            job = server.job_store.create(namespace=namespace, path=folder, collection="docs")
            server.job_store.transition(job.job_id, {JobStatus.PENDING}, JobStatus.RUNNING)
            job_id = job.job_id

        refused = await server.refusal("docs", _ADMIN)

    assert (refused.code, refused.detail) == (code, detail.format(job_id=job_id))
    assert server.config.collections == [folder]
    assert not server.config_path.exists()
    assert await server.has_table("docs")
    assert await server.has_row("docs")

    monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", real_timeout)
    if job_id:
        server.job_store.transition(job_id, {JobStatus.RUNNING}, JobStatus.DONE)

    assert await server.delete("docs", _ADMIN) == CollectionDeleteOutcome(name="docs")


async def test_delete_cancelledDrop_restoresTheFolder(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """A folder without a row keeps its list entry, so the same delete still finds the table."""
    folder = server.folder("docs")
    server.config.collections = [folder]
    await server.seed_table("docs", row=False)
    real = server.store.drop_collection
    dropping = asyncio.Event()

    async def hang(*args: Any, **kwargs: Any) -> None:
        dropping.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(server.store, "drop_collection", hang)
    deletion = asyncio.create_task(server.delete("docs", _ADMIN))
    async with reaping({deletion}):
        async with asyncio.timeout(10):
            await dropping.wait()
        deletion.cancel()
        with pytest.raises(asyncio.CancelledError):
            await deletion
    assert server.config.collections == [folder]
    assert _saved_folders(server) == [folder]
    assert not server.store.lock_for("docs").locked()

    monkeypatch.setattr(server.store, "drop_collection", real)
    assert await server.delete("docs", _ADMIN) == CollectionDeleteOutcome(name="docs")
    assert not await server.has_table("docs")


async def test_delete_otherNamespaceOwnCollectionOfAListedName(server: _Server) -> None:
    """A collection that carries a listed folder's name is that folder's: deleting it needs an admin key."""
    server.config.collections = [server.folder("docs")]
    await server.seed_table("docs", "other")

    assert (await server.refusal("docs", _OTHER_USER)).kind is ServiceErrorKind.ADMIN_REQUIRED
    assert await server.store.get_collection_meta("docs", namespace="other") is not None

    assert await server.delete("docs", _OTHER_ADMIN) == CollectionDeleteOutcome(name="docs")
    assert server.config.collections == []
    assert await server.store.get_collection_meta("docs", namespace="other") is None


async def test_delete_ingestOnlyCollection_neverSavesTheConfig(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No list entry to remove, so a config file that cannot be written does not fail the delete."""
    await server.seed_table("own")

    def refuse(*args: Any) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(collection_registry_service, "save_config", refuse)

    assert await server.delete("own", _USER) == CollectionDeleteOutcome(name="own")
    assert not await server.has_table("own")


async def test_delete_configuredNameTooLongToStore(server: _Server) -> None:
    name = "a" * 70
    server.config.collections = [server.folder(name)]

    assert await server.delete(name, _ADMIN) == CollectionDeleteOutcome(name=name)
    assert server.config.collections == []
    assert _saved_folders(server) == []
    assert name not in server.store._collection_locks


# ---------------------------------------------------------------------------
# add
# ---------------------------------------------------------------------------

_INGEST_LIMIT = 4


class _Runtime:
    """The server's side of an add: real ingest slots, a tracked task and an ingest that only releases the lock."""

    def __init__(self) -> None:
        self.admission = IngestAdmission()
        self.limit = _INGEST_LIMIT
        self.ingests: list[JobIngest] = []
        self.tasks: list[asyncio.Task[None]] = []
        #: The watch, ingest and record steps in the order they happened; ``_Sync`` may share the list.
        self.calls: list[tuple[Any, ...]] = []
        #: What ``watch`` answers: whether watching is on.
        self.watching = False
        self.ingest_done = True
        self.during_ingest: Any = None
        #: When set, runs in place of the ingest's own release of the lock.
        self.hold_ingest: Callable[[JobIngest, asyncio.Lock], Coroutine[Any, Any, None]] | None = None

    def reserve_ingest_slot(self) -> IngestSlot | None:
        return self.admission.reserve(self.limit)

    def watch(self, collection: str, resolved_path: str) -> bool:
        self.calls.append(("watch", collection))
        return self.watching

    async def start_watch(self, collection: str) -> bool:
        self.calls.append(("start_watch", collection))
        return True

    def release_watch(self, collection: str, *, sync: bool) -> None:
        self.calls.append(("release", collection, sync))

    def unwatch(self, collection: str) -> None:
        self.calls.append(("unwatch", collection))

    def start_tracked(
        self, slot: IngestSlot, work: Coroutine[Any, Any, object], *, ingest: PendingIngest
    ) -> None:
        slot.attached = True
        task = asyncio.create_task(work)
        task.add_done_callback(lambda _: slot.release())
        self.tasks.append(task)

    def start_task(self, job_id: str, work: Coroutine[Any, Any, object], *, on_end: Callable[[], None]) -> None:
        raise AssertionError("an add and a delete start no job task")

    def run_ingest(self, ingest: JobIngest, lock: asyncio.Lock, *, collect_files: bool = False) -> PendingIngest:
        assert collect_files, "an add records the files its ingest read"
        return _Pending(functools.partial(self._ingest, ingest, lock))

    async def _ingest(self, ingest: JobIngest, lock: asyncio.Lock) -> IngestOutcome:
        assert lock.locked()
        self.ingests.append(ingest)
        self.calls.append(("ingest", ingest.ingest.command.collection))
        if self.hold_ingest is not None:
            await self.hold_ingest(ingest, lock)
        else:
            lock.release()
        if self.during_ingest is not None:
            self.during_ingest()
        # Runs at the first yield after the ingest returned: the record and the release must come before it.
        asyncio.get_running_loop().call_soon(self.calls.append, ("loop turn",))
        return IngestOutcome(done=self.ingest_done, ingested_files=["/ingested"])

    async def free_slots_taken(self) -> int:
        """The slots still held once every started task has ended."""
        await asyncio.gather(*self.tasks)
        return self.admission._active


@dataclass
class _Pending:
    """An ingest that runs when awaited, as the server's does."""

    ingest: Callable[[], Coroutine[Any, Any, IngestOutcome]]

    def __await__(self) -> Generator[Any, Any, IngestOutcome]:
        return self.ingest().__await__()

    def release_unstarted(self) -> None:
        raise AssertionError("the fake tracked task never ends before its ingest starts")


class _Sync:
    """The two calls an add makes on the collection sync."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def snapshot_folder(self, path: Path) -> dict[str, float]:
        self.calls.append(("snapshot", str(path)))
        return {"/ingested": 1.0}

    def record_added_folder(
        self, name: str, *, done: bool, model: str, snapshot: dict[str, float], ingested_files: list[str]
    ) -> None:
        self.calls.append(("record", name, done, model, snapshot, ingested_files))


async def _add(server: _Server, path: str, caller: AuthIdentity = _ADMIN, model: str | None = None) -> IngestJob:
    return await server.service.add(CollectionAddCommand(path, "http", model), caller)


async def _add_refusal(
    server: _Server, path: str, caller: AuthIdentity = _ADMIN, model: str | None = None
) -> ServiceError:
    with pytest.raises(ServiceError) as raised:
        await _add(server, path, caller, model)
    return raised.value


async def _added_state(server: _Server) -> tuple[Any, ...]:
    """Everything a refused or failed add must leave as it was."""
    return (
        server.lists(),
        _saved_folders(server) if server.config_path.exists() else None,
        server.names_record(),
        sorted((m.name, m.namespace) for m in await server.store.get_all_collections_meta()),
    )


async def test_add_refusalsChangeNothing(server: _Server) -> None:
    """Every refusal carries its kind, code and text, and config, name record, rows, locks and slots are untouched."""
    listed, pinned = server.folder("listed"), server.folder("pinned")
    server.config.collections = [listed]
    server.config.pinned_collections = [pinned]
    await server.seed_row("taken", "other")
    new = server.folder("new")
    too_long = server.folder("a" * 70)
    supported = ", ".join(sorted(EMBEDDER_SPECS))
    conflict = ServiceErrorKind.COLLECTION_CONFLICT
    cases: list[tuple[str, AuthIdentity, str | None, ServiceErrorKind, str, str]] = [
        (new, _USER, None, ServiceErrorKind.ADMIN_REQUIRED, "forbidden", "this operation requires an admin API key"),
        (
            new,
            _ADMIN,
            "no/such-model",
            ServiceErrorKind.VALIDATION,
            "validation_error",
            f"unsupported model 'no/such-model'; supported: {supported}",
        ),
        ("docs", _ADMIN, None, ServiceErrorKind.PATH_UNSAFE, "path_unsafe", "path is unsafe: not_absolute"),
        (
            f"{new}/../new",
            _ADMIN,
            None,
            ServiceErrorKind.PATH_UNSAFE,
            "path_unsafe",
            "path is unsafe: contains_dotdot",
        ),
        (
            server.folder(".ssh"),
            _ADMIN,
            None,
            ServiceErrorKind.PATH_UNSAFE,
            "path_unsafe",
            "path is unsafe: denied_location",
        ),
        (listed, _ADMIN, None, conflict, "conflict", "collection already registered"),
        (pinned, _ADMIN, None, conflict, "conflict", "collection already registered"),
        (server.folder("taken"), _ADMIN, None, conflict, "conflict", "collection name already registered"),
        (
            too_long,
            _ADMIN,
            None,
            conflict,
            "conflict",
            "the folder's collection name is not valid or is longer than 64 characters",
        ),
    ]
    before, locks = await _added_state(server), set(server.store._collection_locks)

    for path, caller, model, kind, code, detail in cases:
        refused = await _add_refusal(server, path, caller, model)
        assert (refused.kind, refused.code, refused.detail) == (kind, code, detail), path
        assert await _added_state(server) == before, path
        assert await server.runtime.free_slots_taken() == 0, path

    server.runtime.limit = 0
    refused = await _add_refusal(server, new)
    assert (refused.kind, refused.code, refused.detail) == (
        ServiceErrorKind.INGEST_BUSY,
        "ingest_busy",
        "too many ingest jobs are running; retry later",
    )
    assert await _added_state(server) == before
    assert server.runtime.ingests == []
    assert set(server.store._collection_locks) == locks


@pytest.mark.parametrize(
    ("failing", "kind", "code"),
    [
        ("first_read", ServiceErrorKind.ADD_FAILED, "internal_error"),
        ("config_save", ServiceErrorKind.CONFIG_PERSIST_FAILED, "config_persist_failed"),
        ("read_under_lock", ServiceErrorKind.ADD_FAILED, "internal_error"),
        ("name_stored_meanwhile", ServiceErrorKind.COLLECTION_CONFLICT, "conflict"),
        ("stub_write", ServiceErrorKind.ADD_FAILED, "internal_error"),
        ("job_create", ServiceErrorKind.ADD_FAILED, "internal_error"),
    ],
)
async def test_add_rollbackOnStubOrJobWriteFailure(
    server: _Server, monkeypatch: pytest.MonkeyPatch, failing: str, kind: ServiceErrorKind, code: str
) -> None:
    """A failed step leaves no list entry, name or stub row, frees the lock and the slot, and the add can be repeated."""
    existing, folder = server.folder("existing"), server.folder("docs")
    server.config.collections = [existing]
    record_folder_names(server.config.db_path, {existing: "existing"})
    real_read = server.store.get_all_collections_meta
    reads = 0

    async def read() -> list[CollectionMeta]:
        nonlocal reads
        reads += 1
        if (failing, reads) in (("first_read", 1), ("read_under_lock", 2)):
            raise OSError("/secret/store/path")
        if (failing, reads) == ("name_stored_meanwhile", 2):
            return [CollectionMeta(name="docs", namespace="other", active_embedding_model="m")]
        return await real_read()

    async def fail_after_writing(meta: CollectionMeta, **kwargs: Any) -> None:
        monkeypatch.setattr(server.store, "update_collection_meta", real_write)
        await real_write(meta, **kwargs)
        raise OSError("/secret/store/path")

    real_write = server.store.update_collection_meta
    with monkeypatch.context() as patched:
        patched.setattr(server.store, "get_all_collections_meta", read)
        if failing == "config_save":
            _fail_once(patched, collection_registry_service, "save_config")
        elif failing == "stub_write":
            patched.setattr(server.store, "update_collection_meta", fail_after_writing)
        elif failing == "job_create":
            _fail_once(patched, server.job_store, "create")

        refused = await _add_refusal(server, folder)

    assert (refused.kind, refused.code) == (kind, code)
    assert "/secret" not in refused.detail
    assert server.config.collections == [existing]
    if server.config_path.exists():
        assert _saved_folders(server) == [existing]
    assert server.names_record() == {existing: "existing"}
    assert not await server.has_row("docs")
    assert "docs" not in server.store._collection_locks
    assert await server.runtime.free_slots_taken() == 0
    assert server.runtime.ingests == []

    job = await _add(server, folder)
    assert (job.collection, server.config.collections) == ("docs", [existing, folder])


async def test_add_lockTimeout_rollsBack(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = server.folder("docs")
    monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", 0.01)

    async with server.store.locked_collection("docs"):
        refused = await _add_refusal(server, folder)
        assert server.store.lock_for("docs").locked()

    assert (refused.kind, refused.code, refused.detail) == (
        ServiceErrorKind.STORE_BUSY,
        "store_busy",
        "collection is busy with another write; retry later",
    )
    assert server.config.collections == []
    assert _saved_folders(server) == []
    assert server.names_record() == {}
    assert not await server.has_row("docs")
    assert await server.runtime.free_slots_taken() == 0
    assert server.runtime.ingests == []


async def test_add_sameFolderTwiceAtOnce_oneJob(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both adds pass the first listed-path check before either records the folder; the second check refuses one."""
    folder = server.folder("docs")
    real_read = server.store.get_all_collections_meta
    both_reading = asyncio.Barrier(2)
    reads = 0

    async def read() -> list[CollectionMeta]:
        nonlocal reads
        reads += 1
        if reads <= both_reading.parties:
            await both_reading.wait()
        return await real_read()

    monkeypatch.setattr(server.store, "get_all_collections_meta", read)

    async with asyncio.timeout(10):
        outcomes = await asyncio.gather(
            _add(server, f"{folder}/"), _add(server, folder, _OTHER_ADMIN), return_exceptions=True
        )

    [job] = [o for o in outcomes if isinstance(o, IngestJob)]
    [refused] = [o for o in outcomes if isinstance(o, ServiceError)]
    assert refused.detail == "collection already registered"
    assert server.config.collections == [folder]
    assert _saved_folders(server) == [folder]
    assert server.names_record() == {folder: "docs"}
    assert await server.runtime.free_slots_taken() == 0
    [ingest] = server.runtime.ingests
    command = ingest.ingest.command
    assert (ingest.job_id, command.collection, ingest.ingest.resolved_path, ingest.namespace, command.ingested_by) == (
        job.job_id,
        "docs",
        folder,
        job.namespace,
        "http",
    )
    assert (command.path_kind, ingest.cancel_if_unstarted) == ("any", True)
    assert command.path == (f"{folder}/" if job.namespace == "default" else folder)
    row = await server.store.get_collection_meta("docs", namespace=job.namespace)
    assert row is not None
    assert row.active_embedding_model == server.config.embedding_model
    assert not server.store.lock_for("docs").locked()


@pytest.mark.parametrize("delete_step", ["waits_for_lock", "drops_table", "row_gone"])
async def test_add_againstDeleteOfSameFolder_noHalfState(
    server: _Server, monkeypatch: pytest.MonkeyPatch, delete_step: str
) -> None:
    """An add beside a delete of the same folder is refused, or runs after the delete; no half state is left."""
    folder = server.folder("docs")
    server.config.collections = [folder]
    record_folder_names(server.config.db_path, {folder: "docs"})
    await server.seed_table("docs")
    reached, proceed = asyncio.Event(), asyncio.Event()
    lock = server.store.lock_for("docs")

    if delete_step == "waits_for_lock":
        await lock.acquire()
    else:
        attribute = "drop_collection" if delete_step == "drops_table" else "delete_collection_meta"
        real = getattr(server.store, attribute)

        async def pause(*args: Any, **kwargs: Any) -> None:
            if delete_step == "row_gone":
                await real(*args, **kwargs)
            reached.set()
            await proceed.wait()
            if delete_step == "drops_table":
                await real(*args, **kwargs)

        monkeypatch.setattr(server.store, attribute, pause)

    deletion = asyncio.create_task(server.delete("docs", _ADMIN))
    tasks: set[asyncio.Task[Any]] = {deletion}
    async with reaping(tasks), asyncio.timeout(10):
        if delete_step == "waits_for_lock":
            await _parked(lock, deletion)
            assert (await _add_refusal(server, folder)).detail == "collection already registered"
            lock.release()
            assert await deletion == CollectionDeleteOutcome(name="docs")
        else:
            await reached.wait()
            if delete_step == "drops_table":
                assert (await _add_refusal(server, folder)).detail == "collection name already registered"
                proceed.set()
                assert await deletion == CollectionDeleteOutcome(name="docs")
            else:
                addition = asyncio.create_task(_add(server, folder))
                tasks.add(addition)
                await _parked(lock, addition)
                proceed.set()
                assert await deletion == CollectionDeleteOutcome(name="docs")
                assert (await addition).collection == "docs"

    re_added = delete_step == "row_gone"
    assert server.config.collections == ([folder] if re_added else [])
    assert _saved_folders(server) == server.config.collections
    assert server.names_record() == ({folder: "docs"} if re_added else {})
    assert await server.has_row("docs") is re_added
    assert not await server.has_table("docs")
    assert await server.runtime.free_slots_taken() == 0
    assert len(server.runtime.ingests) == int(re_added)


async def test_add_pinsTheGivenModel_andKeepsUnrecordedNames(server: _Server) -> None:
    """A given model lands on the stub row; a lost name record renames no configured folder."""
    first, second = server.folder("a/docs"), server.folder("b/docs")
    server.config.collections = [first]
    model = next(m for m in sorted(EMBEDDER_SPECS) if m != server.config.embedding_model)

    job = await _add(server, second, model=model)

    assert server.names_record() == {first: "docs", second: job.collection}
    assert job.collection != "docs"
    row = await server.store.get_collection_meta(job.collection, namespace="default")
    assert row is not None
    assert row.active_embedding_model == model
    assert await server.runtime.free_slots_taken() == 0


def _record_created_jobs(server: _Server, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    created: list[str] = []
    real = server.job_store.create

    def create(*args: Any, **kwargs: Any) -> IngestJob:
        job = real(*args, **kwargs)
        created.append(job.job_id)
        return job

    monkeypatch.setattr(server.job_store, "create", create)
    return created


async def _assert_add_taken_back(server: _Server) -> None:
    assert server.config.collections == []
    assert _saved_folders(server) == []
    assert server.names_record() == {}
    assert not await server.has_row("docs")
    assert await server.runtime.free_slots_taken() == 0
    assert server.runtime.ingests == []


@pytest.mark.parametrize("cancelled_at", ["lock_wait", "read_under_lock", "stub_write"])
async def test_add_cancelled_rollsBack(server: _Server, monkeypatch: pytest.MonkeyPatch, cancelled_at: str) -> None:
    folder = server.folder("docs")
    reached = asyncio.Event()
    lock = server.store.lock_for("docs")
    real_read, real_write = server.store.get_all_collections_meta, server.store.update_collection_meta
    reads = 0

    async def hang() -> None:
        reached.set()
        await asyncio.Event().wait()

    async def read() -> list[CollectionMeta]:
        nonlocal reads
        reads += 1
        if reads == 2:
            await hang()
        return await real_read()

    async def write(meta: CollectionMeta, **kwargs: Any) -> None:
        await real_write(meta, **kwargs)
        await hang()

    if cancelled_at == "lock_wait":
        await lock.acquire()
    elif cancelled_at == "read_under_lock":
        monkeypatch.setattr(server.store, "get_all_collections_meta", read)
    else:
        monkeypatch.setattr(server.store, "update_collection_meta", write)

    addition = asyncio.create_task(_add(server, folder))
    async with reaping({addition}), asyncio.timeout(10):
        if cancelled_at == "lock_wait":
            await _parked(lock, addition)
        else:
            await reached.wait()
        addition.cancel()
        with pytest.raises(asyncio.CancelledError):
            await addition

    await _assert_add_taken_back(server)
    if cancelled_at == "lock_wait":
        # The holder's lock is not the add's to release.
        assert lock.locked()
    else:
        assert "docs" not in server.store._collection_locks


@pytest.mark.parametrize("took_slot", [False, True])
async def test_add_startTrackedFails_rollsBack(
    server: _Server, monkeypatch: pytest.MonkeyPatch, took_slot: bool
) -> None:
    folder = server.folder("docs")
    works: list[Coroutine[Any, Any, None]] = []

    def refuse(slot: IngestSlot, work: Coroutine[Any, Any, None], *, ingest: PendingIngest) -> None:
        slot.attached = took_slot
        works.append(work)
        raise RuntimeError("/secret/store/path")

    monkeypatch.setattr(server.runtime, "start_tracked", refuse)
    server.runtime.watching = True
    created = _record_created_jobs(server, monkeypatch)

    refused = await _add_refusal(server, folder)

    assert (refused.kind, refused.detail) == (ServiceErrorKind.ADD_FAILED, "internal error")
    [work] = works
    assert inspect.getcoroutinestate(work) == inspect.CORO_CLOSED
    assert server.runtime.calls == [("watch", "docs"), ("unwatch", "docs")]
    [job_id] = created
    job = server.job_store.get(job_id)
    assert job is not None
    assert job.status is JobStatus.CANCELLED
    await _assert_add_taken_back(server)
    assert "docs" not in server.store._collection_locks


@pytest.mark.parametrize(
    "case",
    ["all_pass", "watching_off", "start_raises", "start_refused", "snapshot_raises", "record_raises", "ingest_failed",
     "delisted", "release_raises", "ingest_raises"],
)
async def test_add_backgroundOrder_failureInWatchOrRecordKeepsIngest(
    server: _Server, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Watch entry before the answer, then start, snapshot, ingest, record, release, with no yield after the ingest; a
    failing watch or record step never stops the ingest or keeps the lock or slot."""
    folder = server.folder("docs")
    runtime, sync = server.runtime, server.sync
    sync.calls = runtime.calls
    runtime.watching = case != "watching_off"
    runtime.ingest_done = case != "ingest_failed"
    if case == "start_raises":
        _fail_once(monkeypatch, runtime, "start_watch")
    elif case == "start_refused":

        async def refused(collection: str) -> bool:
            return False

        monkeypatch.setattr(runtime, "start_watch", refused)
    elif case == "snapshot_raises":
        _fail_once(monkeypatch, sync, "snapshot_folder")
    elif case == "record_raises":
        _fail_once(monkeypatch, sync, "record_added_folder")
    elif case == "delisted":
        runtime.during_ingest = server.config.collections.clear
    elif case == "release_raises":
        real_release = runtime.release_watch

        def release_then_fail(collection: str, *, sync: bool) -> None:
            real_release(collection, sync=sync)
            raise OSError("watcher gone")

        monkeypatch.setattr(runtime, "release_watch", release_then_fail)
    elif case == "ingest_raises":

        def broken_ingest() -> None:
            raise OSError("ingest task broke")

        runtime.during_ingest = broken_ingest

    await _add(server, folder)
    # The answer comes with the entry recorded and nothing of the background work done.
    assert runtime.calls == [("watch", "docs")]
    [task] = runtime.tasks
    await asyncio.wait([task])
    await asyncio.sleep(0)
    assert runtime.admission._active == 0
    # Only the ingest's own error leaves the background work.
    assert (task.exception() is not None) is (case == "ingest_raises")

    model = server.config.embedding_model
    start = [("start_watch", "docs")]
    snapshot = [("snapshot", folder)]
    taken = {} if case == "snapshot_raises" else {"/ingested": 1.0}
    done = case not in ("ingest_failed", "ingest_raises")
    record = [("record", "docs", done, model, taken, ["/ingested"])]
    if case in ("watching_off", "start_raises", "start_refused"):
        start, snapshot, record, release = [], [], [], []
    else:
        release = [("release", "docs", done)]
        if case == "snapshot_raises":
            snapshot = []
        if case in ("record_raises", "delisted", "ingest_raises"):
            record = []
    # A raising ingest never returned, so it scheduled no turn.
    turn = [] if case == "ingest_raises" else [("loop turn",)]
    expected = [("watch", "docs"), *start, *snapshot, ("ingest", "docs"), *record, *release, *turn]
    assert runtime.calls == expected
    assert not server.store.lock_for("docs").locked()


async def test_delete_duringAddIngest_refusedAndKeepsWatch(server: _Server) -> None:
    """A delete that waits on the lock the add handed to its ingest, or comes while that ingest runs, is refused and
    stops no watch (S31); after the job it deletes and unwatches."""
    folder = server.folder("docs")
    server.runtime.watching = True
    claim, finish = asyncio.Event(), asyncio.Event()

    async def hold(ingest: JobIngest, lock: asyncio.Lock) -> None:
        await claim.wait()
        server.job_store.transition(ingest.job_id, {JobStatus.PENDING}, JobStatus.RUNNING)
        lock.release()
        await finish.wait()
        server.job_store.transition(ingest.job_id, {JobStatus.RUNNING}, JobStatus.DONE)

    server.runtime.hold_ingest = hold
    job = await _add(server, folder)
    lock = server.store.lock_for("docs")
    waiting = asyncio.create_task(server.delete("docs", _ADMIN))
    async with reaping({waiting, *server.runtime.tasks}), asyncio.timeout(10):
        await _parked(lock, waiting)
        claim.set()
        with pytest.raises(ServiceError) as raised:
            await waiting
        assert raised.value.kind is ServiceErrorKind.COLLECTION_IN_USE
        refused = await server.refusal("docs", _ADMIN)
        assert (refused.kind, refused.detail) == (
            ServiceErrorKind.COLLECTION_IN_USE,
            f"job {job.job_id} is in progress; retry after it completes",
        )
        assert ("unwatch", "docs") not in server.runtime.calls
        assert server.config.collections == [folder]
        finish.set()
        await asyncio.gather(*server.runtime.tasks)

    assert await server.delete("docs", _ADMIN) == CollectionDeleteOutcome(name="docs")
    assert server.runtime.calls[-1] == ("unwatch", "docs")


async def test_add_rollbackSaveFails_loggedAsError(
    server: _Server, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure that started the rollback still reaches the caller."""
    saves = 0
    real_save = collection_registry_service.save_config

    def save(*args: Any) -> None:
        nonlocal saves
        saves += 1
        if saves > 1:
            raise OSError("read-only")
        real_save(*args)

    monkeypatch.setattr(collection_registry_service, "save_config", save)
    _fail_once(monkeypatch, server.job_store, "create")

    refused = await _add_refusal(server, server.folder("docs"))

    assert refused.kind is ServiceErrorKind.ADD_FAILED
    assert ("ERROR", "Failed to rollback config after a failed add") in [
        (r.levelname, r.getMessage()) for r in caplog.records
    ]
    assert server.config.collections == []


async def test_add_graphRemovalFails_stillAccepted(
    server: _Server, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(collection: str) -> None:
        raise OSError("graph tables unavailable")

    monkeypatch.setattr(server.store, "drop_orphan_graph", fail)
    folder = server.folder("docs")

    with caplog.at_level(logging.WARNING):
        job = await _add(server, folder)

    assert job.collection == "docs"
    assert server.config.collections == [folder]
    assert await server.has_row("docs")
    assert any(r.levelno == logging.WARNING and "old graph data" in r.getMessage() for r in caplog.records)


async def test_reservedNames_followAddDeleteAndRollback(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    async def free() -> bool:
        try:
            await server.store.assert_collection_creatable("docs", "tenant")
        except CollectionOwnershipError:
            return False
        return True

    folder = server.folder("docs")
    with monkeypatch.context() as patch:
        _fail_once(patch, server.job_store, "create")
        await _add_refusal(server, folder)
    assert await free(), "a failed add leaves the name free"

    await _add(server, folder)
    await server.runtime.free_slots_taken()
    await server.store.delete_collection_meta("docs", "default")
    assert not await free()

    async def fail_drop(name: str) -> None:
        assert await free(), "the delete delisted the folder"
        raise OSError("drop")

    with monkeypatch.context() as patch:
        patch.setattr(server.store, "drop_collection_graph", fail_drop)
        assert (await server.refusal("docs", _ADMIN)).kind is ServiceErrorKind.COLLECTION_DROP_FAILED
    assert not await free(), "a failed drop lists the folder again"

    with monkeypatch.context() as patch:
        _fail_once(patch, collection_registry_service, "save_config")
        assert (await server.refusal("docs", _ADMIN)).kind is ServiceErrorKind.CONFIG_PERSIST_FAILED
    assert not await free()

    assert await server.delete("docs", _ADMIN) == CollectionDeleteOutcome("docs")
    assert await free()


async def test_reservedNamesFailure_isLoggedAndKeepsTheRollback(
    server: _Server, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(names: object) -> None:
        raise OSError("reserve")

    folder = server.folder("docs")
    monkeypatch.setattr(server.store, "set_reserved_collection_names", fail)
    with monkeypatch.context() as patch:
        _fail_once(patch, server.job_store, "create")
        assert (await _add_refusal(server, folder)).kind is ServiceErrorKind.ADD_FAILED
    await _assert_add_taken_back(server)

    await _add(server, folder)
    await server.runtime.free_slots_taken()

    async def fail_drop(name: str) -> None:
        raise OSError("drop")

    with monkeypatch.context() as patch:
        patch.setattr(server.store, "drop_collection_graph", fail_drop)
        assert (await server.refusal("docs", _ADMIN)).kind is ServiceErrorKind.COLLECTION_DROP_FAILED
    assert _saved_folders(server) == [folder]
    assert "Could not reserve the configured folder names" in caplog.text


@pytest.mark.parametrize("own_work", ["ingest", "graph_cleanup"])
async def test_add_whileOwnWorkRunsBeforeTheRow_succeeds(server: _Server, own_work: str) -> None:
    """S40: the namespace's ingest or graph cleanup of the name, with no row yet, does not turn its add away."""
    folder = server.folder("docs")
    if own_work == "ingest":
        async with server.store.collection_writer("docs", "other"):
            await server.store.ensure_collection("docs", _DIM, namespace="other")
            await _add(server, folder, _OTHER_ADMIN)
    else:
        async with server.store.locked_collection("docs"):
            addition = asyncio.create_task(_add(server, folder, _OTHER_ADMIN))
            await _parked(server.store.lock_for("docs"), addition)
            await server.store.drop_collection_graph("docs")
        await addition

    assert await server.store.collection_owners("docs") == {"other"}
    await server.store.assert_collection_creatable("docs", "other")
    await server.runtime.free_slots_taken()
