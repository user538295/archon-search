"""``CollectionRegistryService.delete``: the rules of removing a collection (roadmap S14), over a real store."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from archon_search import constants
from archon_search._types import ChunkRecord
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.jobs.store import JobStatus, JobStore
from archon_search.progress import (
    CollectionProgress,
    IndexingStateStore,
    IndexingStatus,
)
from archon_search.services import collection_registry_service
from archon_search.services.authz import AuthIdentity
from archon_search.services.collection_registry_service import (
    CollectionDeleteCommand,
    CollectionDeleteOutcome,
    CollectionRegistryService,
)
from archon_search.services.container import (
    build_collection_registry_service_from_state,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import SearchStore
from archon_search.sync import record_folder_names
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

    @property
    def service(self) -> CollectionRegistryService:
        return build_collection_registry_service_from_state(
            SimpleNamespace(
                search_store=self.store,
                config=self.config,
                state_store=self.state_store,
                job_store=self.job_store,
                config_path=self.config_path,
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
