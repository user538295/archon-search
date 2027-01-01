"""``CollectionsService.update``: the rules of a collection's model and default-expiry change (roadmap S13)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.jobs.store import JobStatus, JobStore
from archon_search.model_specs import EMBEDDER_SPECS
from archon_search.services.authz import AuthIdentity
from archon_search.services.collections_service import (
    CollectionsService,
    CollectionUpdateCommand,
)
from archon_search.services.container import build_collections_service_from_state
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import STORE_SCHEMA_VERSION, StoreBusyError
from tests.services.test_collections_service import _Store

DEFAULT = AuthIdentity(namespace="default", admin=False)
ADMIN = AuthIdentity(namespace="default", admin=True)

_MODEL_A = "BAAI/bge-small-en-v1.5"  # 384
_MODEL_B = "sentence-transformers/all-MiniLM-L6-v2"  # 384
_MODEL_OTHER_SIZE = "BAAI/bge-base-en-v1.5"  # 768


class _UpdateStore(_Store):
    """``_Store`` plus the locked read, the row write and the stored vector size; records the writes."""

    def __init__(
        self,
        rows: list[CollectionMeta],
        *,
        dimension: int | None = 384,
        gone_under_lock: bool = False,
        busy: bool = False,
        fail_locked_read: bool = False,
        unconfigured_under_lock: SearchConfig | None = None,
        appears_under_lock: CollectionMeta | None = None,
        added_under_lock: str | None = None,
        fail_reread: bool = False,
        writing: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(rows, **kwargs)
        self.appears_under_lock = appears_under_lock
        self.added_under_lock = added_under_lock
        self.fail_reread = fail_reread
        self.writing = writing
        self.dimension = dimension
        self.gone_under_lock = gone_under_lock
        self.busy = busy
        self.fail_locked_read = fail_locked_read
        self.unconfigured_under_lock = unconfigured_under_lock
        self.locks: list[str] = []
        self.writes: list[CollectionMeta] = []

    async def other_spelling(self, name: str) -> str | None:
        return None

    @asynccontextmanager
    async def locked_collection_meta(self, collection: str, namespace: str) -> AsyncIterator[CollectionMeta | None]:
        self.locks.append(collection)
        if self.busy:
            raise StoreBusyError(timeout_s=1)
        if self.fail_locked_read:
            raise OSError("/secret/lancedb/path")
        if self.gone_under_lock:
            self.rows = [r for r in self.rows if r.name != collection]
        if self.unconfigured_under_lock is not None:
            self.unconfigured_under_lock.collections.clear()
            if self.added_under_lock is not None:
                self.unconfigured_under_lock.collections.append(self.added_under_lock)
        if self.appears_under_lock is not None:
            self.rows = [*self.rows, self.appears_under_lock]
        yield await self.get_collection_meta(collection, namespace)

    async def get_all_collections_meta(self) -> list[CollectionMeta]:
        if self.fail_reread and self.locks:
            raise OSError("/secret/lancedb/path")
        return await super().get_all_collections_meta()

    async def update_collection_meta(self, meta: CollectionMeta, *, _locked_by_caller: bool = False) -> None:
        assert _locked_by_caller
        self.writes.append(meta)
        self.rows = [r for r in self.rows if (r.name, r.namespace) != (meta.name, meta.namespace)] + [meta]

    async def get_stored_vector_dimension(self, collection: str, namespace: str) -> int | None:
        return self.dimension

    def has_active_writer(self, collection: str) -> bool:
        return self.writing


def _folders(tmp_path: Path, *folders: str) -> SearchConfig:
    return SearchConfig(
        collections=[str(tmp_path / f) for f in folders], embedding_model=_MODEL_A, db_path=str(tmp_path / "db")
    )


def _service(
    store: _UpdateStore, tmp_path: Path, *folders: str, job_store: JobStore | None = None
) -> CollectionsService:
    return CollectionsService(store, _folders(tmp_path, *folders), job_store=job_store)


def _jobs(tmp_path: Path) -> JobStore:
    return JobStore(path=tmp_path / "jobs.json")


def _reindex(jobs: JobStore, status: JobStatus) -> str:
    """The id of a reindex job of ``docs`` in *status*."""
    job = jobs.create_reindex("docs")
    jobs.update(job.job_id, status=status)
    return job.job_id


def _row(name: str = "docs", **kwargs) -> CollectionMeta:
    return CollectionMeta(name=name, **{"active_embedding_model": _MODEL_A, "default_ttl_seconds": 60, **kwargs})


def _command(collection: str = "docs", **kwargs) -> CollectionUpdateCommand:
    return CollectionUpdateCommand(collection=collection, **kwargs)


async def _refusal(service: CollectionsService, command: CollectionUpdateCommand) -> tuple[ServiceErrorKind, str]:
    with pytest.raises(ServiceError) as raised:
        await service.update(command, DEFAULT)
    return raised.value.kind, raised.value.detail


_UNKNOWN = f"unsupported model 'nope'; supported: {', '.join(sorted(EMBEDDER_SPECS))}"
_RANGE = "default_ttl_seconds must be between 1 and 2147483647"
_NO_SOURCE = "collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed"
_MISMATCH = f"dimension mismatch: stored vectors have dimension 384, but model {_MODEL_OTHER_SIZE!r} produces dimension 768"


@pytest.mark.parametrize(
    ("command", "folders", "chunks", "detail"),
    [
        pytest.param({"embedding_model": "nope", "default_ttl_seconds": 10}, ("docs",), 3, _UNKNOWN, id="unknown"),
        pytest.param({"embedding_model": _MODEL_B, "default_ttl_seconds": 0}, ("docs",), 3, _RANGE, id="ttl-low"),
        pytest.param({"default_ttl_seconds": 2147483648}, ("docs",), 3, _RANGE, id="ttl-high"),
        pytest.param(
            {"embedding_model": _MODEL_OTHER_SIZE, "default_ttl_seconds": 10}, ("docs",), 3, _MISMATCH, id="size"
        ),
        pytest.param(
            {"embedding_model": _MODEL_OTHER_SIZE, "default_ttl_seconds": 10}, ("docs",), 0, _MISMATCH, id="emptied"
        ),
        pytest.param({"embedding_model": _MODEL_B, "default_ttl_seconds": 10}, (), 3, _NO_SOURCE, id="no-folder"),
    ],
)
async def test_update_refusalsWriteNothing(tmp_path: Path, command, folders, chunks, detail) -> None:
    store = _UpdateStore([_row()], chunks={"docs": chunks})

    refused = await _refusal(_service(store, tmp_path, *folders), _command(**command))

    assert refused == (ServiceErrorKind.VALIDATION, detail)
    assert store.writes == []
    # A bad value is refused before the lock is taken.
    assert store.locks == ([] if detail in (_UNKNOWN, _RANGE) else ["docs"])


async def test_update_sourceFolderReadUnderLock(tmp_path: Path) -> None:
    config = SearchConfig(
        collections=[str(tmp_path / "docs")], embedding_model=_MODEL_A, db_path=str(tmp_path / "db")
    )
    store = _UpdateStore([_row()], chunks={"docs": 3}, unconfigured_under_lock=config)

    refused = await _refusal(CollectionsService(store, config), _command(embedding_model=_MODEL_B))

    assert refused == (ServiceErrorKind.VALIDATION, _NO_SOURCE)
    assert store.writes == []


async def test_update_currentAndStuckPendingModel(tmp_path: Path) -> None:
    # Unpinned row, no source folder: naming the effective current model is no change.
    store = _UpdateStore([_row(active_embedding_model="")], chunks={"docs": 3})
    detail = await _service(store, tmp_path).update(_command(embedding_model=_MODEL_A), DEFAULT)
    assert detail is not None and (detail.pending_embedding_model, store.writes) == (None, [])

    # A stuck switch (no source folder, other size) is refused when asked again, and cancelled by the current model.
    stuck = _row(pending_embedding_model=_MODEL_OTHER_SIZE, needs_reindex=True, reindex_job_id="job-1")
    store = _UpdateStore([stuck], chunks={"docs": 3})
    refused = await _refusal(_service(store, tmp_path), _command(embedding_model=_MODEL_OTHER_SIZE))
    assert refused == (ServiceErrorKind.VALIDATION, _NO_SOURCE)
    refused = await _refusal(_service(store, tmp_path, "docs"), _command(embedding_model=_MODEL_OTHER_SIZE))
    assert refused == (ServiceErrorKind.VALIDATION, _MISMATCH)
    assert store.writes == []

    detail = await _service(store, tmp_path).update(_command(embedding_model=_MODEL_A), DEFAULT)

    assert store.writes == [replace(stuck, pending_embedding_model=None, needs_reindex=False, reindex_job_id=None)]
    assert detail is not None and (detail.active_embedding_model, detail.pending_embedding_model) == (_MODEL_A, None)


async def test_update_appliesBothInOneWrite(tmp_path: Path) -> None:
    row = _row(description_embedding=[0.5])
    store = _UpdateStore([row], chunks={"docs": 3})
    service = _service(store, tmp_path, "docs")

    detail = await service.update(_command(embedding_model=_MODEL_B, default_ttl_seconds=2147483647), DEFAULT)

    pending = replace(row, pending_embedding_model=_MODEL_B, needs_reindex=True, default_ttl_seconds=2147483647)
    assert store.writes == [pending]
    assert detail is not None and (detail.pending_embedding_model, detail.default_ttl_seconds) == (_MODEL_B, 2147483647)

    # Neither setting, and the pending model asked again: nothing is written.
    for command in (_command(), _command(embedding_model=_MODEL_B)):
        assert await service.update(command, DEFAULT) is not None
    assert store.writes == [pending]

    # Omitted keeps the expiry; ``None`` removes it.
    await service.update(_command(embedding_model=_MODEL_A), DEFAULT)
    assert store.writes[-1].default_ttl_seconds == 2147483647
    await service.update(_command(default_ttl_seconds=None), DEFAULT)
    assert store.writes[-1].default_ttl_seconds is None

    # Without chunks the model switches at once, with the expiry, in the same write; a pending switch is cleared.
    switching = replace(row, pending_embedding_model=_MODEL_B, needs_reindex=True, reindex_job_id="job-1")
    store = _UpdateStore([switching], dimension=None)
    await _service(store, tmp_path, "docs").update(
        _command(embedding_model=_MODEL_OTHER_SIZE, default_ttl_seconds=1), DEFAULT
    )
    assert store.writes == [
        replace(row, active_embedding_model=_MODEL_OTHER_SIZE, description_embedding=None, default_ttl_seconds=1)
    ]


async def test_update_notVisibleAndFailures(tmp_path: Path) -> None:
    # Another namespace's collection, also for an admin key, is "not visible" before any value is looked at.
    store = _UpdateStore([_row("theirs", namespace="alice")])
    service = _service(store, tmp_path, "theirs", "unstored")
    for caller in (DEFAULT, ADMIN):
        assert await service.update(_command("theirs", embedding_model="nope", default_ttl_seconds=0), caller) is None
    assert await service.update(_command("unknown", default_ttl_seconds=0), DEFAULT) is None
    assert (store.locks, store.writes) == ([], [])

    store = _UpdateStore([_row()], gone_under_lock=True)
    assert await _service(store, tmp_path, "docs").update(_command(default_ttl_seconds=10), DEFAULT) is None
    assert store.writes == []

    for failure, kind in (
        ({"busy": True}, ServiceErrorKind.STORE_BUSY),
        ({"fail_locked_read": True}, ServiceErrorKind.METADATA_STORE_ERROR),
        ({"fail_meta": True}, ServiceErrorKind.METADATA_STORE_ERROR),
    ):
        store = _UpdateStore([_row()], **failure)
        refused, detail = await _refusal(_service(store, tmp_path), _command(default_ttl_seconds=10))
        assert (refused, store.writes) == (kind, [])
        assert "/secret" not in detail


@pytest.mark.parametrize("status", [JobStatus.PENDING, JobStatus.RUNNING, JobStatus.CANCELLING])
async def test_update_runningReindex_conflictsOnlyOnModelStateChange(tmp_path: Path, status: JobStatus) -> None:
    jobs = _jobs(tmp_path)
    job_id = _reindex(jobs, status)

    # Nothing pending: another model is refused, with chunks (pending) and without (at once).
    row = _row(reindex_job_id=job_id)
    for chunks in (3, 0):
        store = _UpdateStore([row], chunks={"docs": chunks})
        service = _service(store, tmp_path, "docs", job_store=jobs)
        refused, _ = await _refusal(service, _command(embedding_model=_MODEL_B, default_ttl_seconds=10))
        assert (refused, store.writes) == (ServiceErrorKind.REINDEX_IN_PROGRESS, [])
    assert await service.update(_command(embedding_model=_MODEL_A), DEFAULT) is not None
    assert store.writes == []

    # A pending switch: cancelling it is refused; the pending model again and an expiry change are accepted.
    pending = replace(row, pending_embedding_model=_MODEL_B, needs_reindex=True)
    store = _UpdateStore([pending], chunks={"docs": 3})
    service = _service(store, tmp_path, "docs", job_store=jobs)
    refused, _ = await _refusal(service, _command(embedding_model=_MODEL_A))
    assert (refused, store.writes) == (ServiceErrorKind.REINDEX_IN_PROGRESS, [])
    assert await service.update(_command(embedding_model=_MODEL_B), DEFAULT) is not None
    assert store.writes == []
    assert await service.update(_command(default_ttl_seconds=10), DEFAULT) is not None
    assert store.writes == [replace(pending, default_ttl_seconds=10)]


async def test_update_reindexPointer(tmp_path: Path) -> None:
    jobs = _jobs(tmp_path)

    cancelling = _row(reindex_job_id=_reindex(jobs, JobStatus.CANCELLING))
    store = _UpdateStore([cancelling], chunks={"docs": 3})
    await _service(store, tmp_path, "docs", job_store=jobs).update(_command(default_ttl_seconds=10), DEFAULT)
    assert store.writes == [replace(cancelling, default_ttl_seconds=10)]

    stale = [_reindex(jobs, status) for status in (JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED)]
    for job_id in (*stale, "no-such-job"):
        for command, changed in (
            ({}, {}),
            ({"default_ttl_seconds": 10}, {"default_ttl_seconds": 10}),
            ({"embedding_model": _MODEL_B}, {"pending_embedding_model": _MODEL_B, "needs_reindex": True}),
        ):
            row = _row(reindex_job_id=job_id)
            store = _UpdateStore([row], chunks={"docs": 3})
            detail = await _service(store, tmp_path, "docs", job_store=jobs).update(_command(**command), DEFAULT)
            assert store.writes == [replace(row, reindex_job_id=None, **changed)]
            assert detail is not None and detail.reindex_job_id is None


@pytest.mark.parametrize("busy", ["writer", "job"])
async def test_update_switchAtOnceDuringWrite_storeBusy(tmp_path: Path, busy: str) -> None:
    jobs = _jobs(tmp_path)
    if busy == "job":
        # A write of another namespace's job goes into the same table.
        job = jobs.create(namespace="alice", collection="docs")
        jobs.update(job.job_id, status=JobStatus.RUNNING)
    row = _row()
    store = _UpdateStore([row], writing=busy == "writer")
    service = _service(store, tmp_path, "docs", job_store=jobs)

    refused = await _refusal(service, _command(embedding_model=_MODEL_B, default_ttl_seconds=10))

    assert refused == (ServiceErrorKind.STORE_BUSY, "collection is busy with another write; retry later")
    assert store.writes == []

    # Only a switch at once waits for the write: an expiry, and a switch that stays pending, are saved.
    assert await service.update(_command(default_ttl_seconds=10), DEFAULT) is not None
    store.chunks = {"docs": 3}
    assert await service.update(_command(embedding_model=_MODEL_B), DEFAULT) is not None
    expiring = replace(row, default_ttl_seconds=10)
    assert store.writes == [expiring, replace(expiring, pending_embedding_model=_MODEL_B, needs_reindex=True)]


def _new_record(**kwargs) -> CollectionMeta:
    """The record written for the configured folder ``docs``, which had none."""
    fields = {"active_embedding_model": _MODEL_A, "schema_version": STORE_SCHEMA_VERSION, **kwargs}
    return CollectionMeta(name="docs", namespace="default", **fields)


async def test_update_configuredFolder_createsRecordOnlyWhenNeeded(tmp_path: Path) -> None:
    # The current model, a removal of the expiry or neither setting: the detail is answered and nothing is saved.
    store = _UpdateStore([], dimension=None)
    service = _service(store, tmp_path, "docs")
    for command in (
        _command(),
        _command(embedding_model=_MODEL_A),
        _command(default_ttl_seconds=None),
        _command(embedding_model=_MODEL_A, default_ttl_seconds=None),
    ):
        detail = await service.update(command, DEFAULT)
        assert detail is not None and (detail.searchable, detail.default_ttl_seconds) == (False, None)
    assert (store.locks, store.writes) == ([], [])

    # An expiry creates the record; another model creates it and switches at once.
    detail = await service.update(_command(default_ttl_seconds=10), DEFAULT)
    assert store.writes == [_new_record(default_ttl_seconds=10)]
    assert detail is not None and (detail.searchable, detail.default_ttl_seconds) == (True, 10)

    store = _UpdateStore([], dimension=None)
    detail = await _service(store, tmp_path, "docs").update(_command(embedding_model=_MODEL_OTHER_SIZE), DEFAULT)
    assert store.writes == [_new_record(active_embedding_model=_MODEL_OTHER_SIZE)]
    assert detail is not None and detail.active_embedding_model == _MODEL_OTHER_SIZE

    # With a chunk table the column migrations stay pending, and its chunks make the model pending.
    for command, changed in (
        ({"default_ttl_seconds": 10}, {"default_ttl_seconds": 10}),
        ({"embedding_model": _MODEL_B}, {"pending_embedding_model": _MODEL_B, "needs_reindex": True}),
    ):
        store = _UpdateStore([], chunks={"docs": 3})
        await _service(store, tmp_path, "docs").update(_command(**command), DEFAULT)
        assert store.writes == [_new_record(schema_version=0, **changed)]

    # The model rules apply to the record to be: a refusal saves none.
    store = _UpdateStore([], chunks={"docs": 3})
    refused = await _refusal(
        _service(store, tmp_path, "docs"), _command(embedding_model=_MODEL_OTHER_SIZE, default_ttl_seconds=10)
    )
    assert refused == (ServiceErrorKind.VALIDATION, _MISMATCH)
    store = _UpdateStore([], dimension=None, writing=True)
    refused, _ = await _refusal(_service(store, tmp_path, "docs"), _command(embedding_model=_MODEL_B))
    assert (refused, store.writes) == (ServiceErrorKind.STORE_BUSY, [])


async def test_update_recordCreationRaces(tmp_path: Path) -> None:
    expiry = _command(default_ttl_seconds=10)

    # A row stored meanwhile is changed, not written over.
    appeared = _row(active_embedding_model=_MODEL_B, default_ttl_seconds=None, doc_count=7)
    store = _UpdateStore([], appears_under_lock=appeared, chunks={"docs": 3})
    await _service(store, tmp_path, "docs").update(expiry, DEFAULT)
    assert store.writes == [replace(appeared, default_ttl_seconds=10)]

    # Another namespace took the name, the folder was deleted, or another folder now has its name: not visible, and
    # nothing is created.
    config = _folders(tmp_path, "docs")
    other_folder = str(tmp_path / "elsewhere" / "docs")
    for race in (
        {"appears_under_lock": _row(namespace="alice")},
        {"unconfigured_under_lock": config},
        {"unconfigured_under_lock": config, "added_under_lock": other_folder},
    ):
        config.collections[:] = [str(tmp_path / "docs")]
        store = _UpdateStore([], **race)
        assert await CollectionsService(store, config).update(expiry, DEFAULT) is None
        assert store.writes == []

    store = _UpdateStore([], fail_reread=True)
    refused, detail = await _refusal(_service(store, tmp_path, "docs"), expiry)
    assert (refused, store.writes) == (ServiceErrorKind.METADATA_STORE_ERROR, [])
    assert "/secret" not in detail

    # A folder name the store cannot hold: refused when a record is needed, answered otherwise; the store is not asked.
    name = "x" * 65
    store = _UpdateStore([])
    service = _service(store, tmp_path, name)
    refused = await _refusal(service, _command(name, default_ttl_seconds=10))
    assert refused == (
        ServiceErrorKind.VALIDATION,
        (
            "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter "
            "or digit; a new name has no '__' and no trailing '_'"
        ),
    )
    detail = await service.update(_command(name, embedding_model=_MODEL_A), DEFAULT)
    assert detail is not None and detail.name == name
    assert (store.locks, store.writes, store.meta_calls, store.all_meta_calls) == ([], [], [], 0)


async def test_update_withoutJobStore_skipsJobChecks(tmp_path: Path) -> None:
    jobs = _jobs(tmp_path)
    row = _row(reindex_job_id=_reindex(jobs, JobStatus.RUNNING))
    switch = _command(embedding_model=_MODEL_B)

    # No job store: the pointer is not judged, so it is kept and blocks nothing; a registered writer still does.
    store = _UpdateStore([row], chunks={"docs": 3})
    await _service(store, tmp_path, "docs").update(_command(default_ttl_seconds=10), DEFAULT)
    await _service(store, tmp_path, "docs").update(switch, DEFAULT)
    expiring = replace(row, default_ttl_seconds=10)
    assert store.writes == [expiring, replace(expiring, pending_embedding_model=_MODEL_B, needs_reindex=True)]
    refused, _ = await _refusal(_service(_UpdateStore([row], writing=True), tmp_path, "docs"), switch)
    assert refused == ServiceErrorKind.STORE_BUSY

    # The factory passes the app's job store when there is one.
    state = SimpleNamespace(
        search_store=_UpdateStore([row], chunks={"docs": 3}), config=_folders(tmp_path, "docs"), job_store=jobs
    )
    refused, _ = await _refusal(build_collections_service_from_state(state), switch)
    assert refused == ServiceErrorKind.REINDEX_IN_PROGRESS
    del state.job_store
    assert await build_collections_service_from_state(state).update(switch, DEFAULT) is not None
