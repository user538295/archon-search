"""``CollectionsService.update``: the rules of a collection's model and default-expiry change (roadmap S13)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.model_specs import EMBEDDER_SPECS
from archon_search.services.authz import AuthIdentity
from archon_search.services.collections_service import (
    CollectionsService,
    CollectionUpdateCommand,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import StoreBusyError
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
        **kwargs,
    ) -> None:
        super().__init__(rows, **kwargs)
        self.dimension = dimension
        self.gone_under_lock = gone_under_lock
        self.busy = busy
        self.fail_locked_read = fail_locked_read
        self.unconfigured_under_lock = unconfigured_under_lock
        self.locks: list[str] = []
        self.writes: list[CollectionMeta] = []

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
        yield await self.get_collection_meta(collection, namespace)

    async def update_collection_meta(self, meta: CollectionMeta, *, _locked_by_caller: bool = False) -> None:
        assert _locked_by_caller
        self.writes.append(meta)
        self.rows = [meta if (r.name, r.namespace) == (meta.name, meta.namespace) else r for r in self.rows]

    async def get_stored_vector_dimension(self, collection: str, namespace: str) -> int | None:
        return self.dimension


def _service(store: _UpdateStore, tmp_path: Path, *folders: str) -> CollectionsService:
    config = SearchConfig(
        collections=[str(tmp_path / f) for f in folders], embedding_model=_MODEL_A, db_path=str(tmp_path / "db")
    )
    return CollectionsService(store, config)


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
    # A configured folder without a row has nothing to change yet.
    assert await service.update(_command("unstored", default_ttl_seconds=10), DEFAULT) is None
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
