"""``CollectionsService.list``: membership, entry values, live counts and the status rule (unit)."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.progress import (
    CollectionProgress,
    IndexingState,
    IndexingStateStore,
    IndexingStatus,
)
from archon_search.services.authz import AuthIdentity
from archon_search.services.collections_service import (
    CollectionDetailRecord,
    CollectionRecord,
    CollectionsService,
    CollectionStatus,
)
from archon_search.services.container import (
    build_collections_service,
    build_collections_service_from_state,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import CollectionOwnershipError

DEFAULT = AuthIdentity(namespace="default", admin=False)
ALICE = AuthIdentity(namespace="alice", admin=False)
STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


class _Store:
    """In-memory stand-in for the store reads of the list and the detail; records every call for one collection."""

    def __init__(
        self,
        rows: list[CollectionMeta],
        *,
        chunks: dict[str, int] | None = None,
        docs: dict[str, int] | None = None,
        fail_chunks: frozenset[str] = frozenset(),
        fail_docs: frozenset[str] = frozenset(),
        fail_meta: bool = False,
        acl: dict[str, tuple[int, int]] | None = None,
        fail_acl: frozenset[str] = frozenset(),
    ) -> None:
        self.rows = rows
        self.chunks = chunks or {}
        self.docs = docs or {}
        self.fail_chunks = fail_chunks
        self.fail_docs = fail_docs
        self.fail_meta = fail_meta
        self.chunk_calls: list[tuple[str, str]] = []
        self.doc_calls: list[str] = []
        self.acl = acl or {}
        self.fail_acl = fail_acl
        self.acl_calls: list[str] = []
        self.meta_calls: list[tuple[str, str]] = []
        self.all_meta_calls = 0

    async def get_collection_meta(self, name: str, namespace: str) -> CollectionMeta | None:
        self.meta_calls.append((name, namespace))
        if self.fail_meta:
            raise OSError("/secret/lancedb/path")
        return next((r for r in self.rows if r.name == name and r.namespace == namespace), None)

    async def get_acl_stats(self, collection: str) -> tuple[int, int]:
        self.acl_calls.append(collection)
        if collection in self.fail_acl:
            raise OSError("acl read failed")
        return self.acl.get(collection, (0, 0))

    async def get_all_collections_meta(self) -> list[CollectionMeta]:
        self.all_meta_calls += 1
        if self.fail_meta:
            raise OSError("/secret/lancedb/path")
        return list(self.rows)

    async def count_chunks(self, collection: str, namespace: str) -> int:
        self.chunk_calls.append((collection, namespace))
        if collection in self.fail_chunks:
            raise OSError("chunk count failed")
        return self.chunks.get(collection, 0)

    async def count_documents(self, collection: str) -> int:
        self.doc_calls.append(collection)
        if collection in self.fail_docs:
            raise OSError("doc count failed")
        return self.docs.get(collection, 0)


class _CountingStateStore(IndexingStateStore):
    reads = 0

    def read(self) -> IndexingState | None:
        self.reads += 1
        return super().read()


def _state_store(tmp_path: Path, **statuses: IndexingStatus) -> _CountingStateStore:
    store = _CountingStateStore(tmp_path / "state")
    if statuses:
        store.write(IndexingState(collections={n: CollectionProgress(status=s) for n, s in statuses.items()}))
    return store


def _config(tmp_path: Path, *paths: Path) -> SearchConfig:
    return SearchConfig(
        collections=[str(p) for p in paths], embedding_model="global-model", db_path=str(tmp_path / "db")
    )


async def _list(service: CollectionsService, caller: AuthIdentity = DEFAULT) -> dict[str, CollectionRecord]:
    items = (await service.list(caller)).items
    return {item.name: item for item in items}


async def test_list_membershipByNamespace(tmp_path: Path) -> None:
    store = _Store(
        [
            CollectionMeta(name="zeta", namespace="default"),
            CollectionMeta(name="mine", namespace="alice"),
            CollectionMeta(name="taken", namespace="alice"),
            CollectionMeta(name="twice", namespace="default", description="default row"),
            CollectionMeta(name="twice", namespace="alice", description="alice row"),
            # The other order, so a "last row wins" keying fails for one of the two callers.
            CollectionMeta(name="thrice", namespace="alice", description="alice row"),
            CollectionMeta(name="thrice", namespace="default", description="default row"),
        ]
    )
    config = _config(tmp_path, tmp_path / "taken", tmp_path / "fresh")
    service = CollectionsService(store, config, _state_store(tmp_path))

    default = await service.list(DEFAULT)
    alice = await service.list(ALICE)

    assert [i.name for i in default.items] == ["fresh", "thrice", "twice", "zeta"]
    assert [i.name for i in alice.items] == ["mine", "taken", "thrice", "twice"]
    for outcome, namespace in ((default, "default"), (alice, "alice")):
        by_name = {i.name: i for i in outcome.items}
        for name in ("twice", "thrice"):
            assert by_name[name].namespace == namespace
            assert by_name[name].description == f"{namespace} row"
    # A configured folder another namespace stored is hidden from the default one, but its owner sees the path.
    assert {i.name: i.path for i in alice.items}["taken"] == str(tmp_path / "taken")


async def test_status_recordedElseIndexedElseNotYet(tmp_path: Path) -> None:
    recorded = {
        "p": IndexingStatus.PENDING,
        "i": IndexingStatus.IN_PROGRESS,
        "d": IndexingStatus.DONE,
        "f": IndexingStatus.FAILED,
    }
    rows = [CollectionMeta(name=n) for n in (*recorded, "full", "empty")]
    store = _Store(rows, chunks={"f": 3, "full": 3})

    entries = await _list(CollectionsService(store, _config(tmp_path), _state_store(tmp_path, **recorded)))

    assert {n: e.status for n, e in entries.items()} == {
        "p": CollectionStatus.PENDING,
        "i": CollectionStatus.IN_PROGRESS,
        "d": CollectionStatus.DONE,
        "f": CollectionStatus.FAILED,
        "full": CollectionStatus.INDEXED,
        "empty": CollectionStatus.NOT_YET_INDEXED,
    }


@pytest.mark.parametrize(
    "content", [None, b"{not json", b"[]", b"\xff\xfe\x00"], ids=["missing", "corrupt", "wrong-shape", "not-utf8"]
)
async def test_status_recordedElseIndexedElseNotYet_badState(tmp_path: Path, content: bytes | None) -> None:
    state_store = _state_store(tmp_path)
    if content is not None:
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / ".indexing_state.json").write_bytes(content)
    store = _Store([CollectionMeta(name="full"), CollectionMeta(name="empty")], chunks={"full": 1})

    entries = await _list(CollectionsService(store, _config(tmp_path), state_store))

    assert entries["full"].status == CollectionStatus.INDEXED
    assert entries["empty"].status == CollectionStatus.NOT_YET_INDEXED


async def test_counts_failure_fallsBackToSavedOrLastIndexed(tmp_path: Path) -> None:
    rows = [
        CollectionMeta(name="saved", chunk_count=5, doc_count=2),
        CollectionMeta(name="stamped", chunk_count=0, last_indexed=STAMP),
        CollectionMeta(name="never", chunk_count=0),
        CollectionMeta(name="docfail", chunk_count=9),
    ]
    store = _Store(
        rows,
        chunks={"docfail": 4},
        docs={"saved": 2, "stamped": 1},
        fail_chunks=frozenset({"saved", "stamped", "never"}),
        fail_docs=frozenset({"docfail"}),
    )

    entries = await _list(CollectionsService(store, _config(tmp_path), _state_store(tmp_path)))

    assert {n: (e.chunk_count, e.doc_count, e.status) for n, e in entries.items()} == {
        "saved": (0, 2, CollectionStatus.INDEXED),
        "stamped": (0, 1, CollectionStatus.INDEXED),
        "never": (0, 0, CollectionStatus.NOT_YET_INDEXED),
        "docfail": (4, 0, CollectionStatus.INDEXED),
    }


async def test_counts_ownershipRefusal_showsNothingOfTheOtherNamespace(tmp_path: Path) -> None:
    class _Recreated(_Store):
        async def count_chunks(self, collection: str, namespace: str) -> int:
            raise CollectionOwnershipError(collection, namespace)

    store = _Recreated([CollectionMeta(name="moved", chunk_count=5, last_indexed=STAMP)], docs={"moved": 8})

    entry = (await _list(CollectionsService(store, _config(tmp_path), _state_store(tmp_path))))["moved"]

    assert (entry.doc_count, entry.chunk_count, entry.status) == (0, 0, CollectionStatus.NOT_YET_INDEXED)
    assert store.doc_calls == []


async def test_counts_storeOutage_logsOneWarningPerList(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    names = frozenset({"one", "two", "three"})
    store = _Store([CollectionMeta(name=n) for n in names], fail_chunks=names, fail_docs=names)

    with caplog.at_level(logging.DEBUG, logger="archon_search.services.collections_service"):
        await _list(CollectionsService(store, _config(tmp_path), _state_store(tmp_path)))

    [record] = [r for r in caplog.records if r.name == "archon_search.services.collections_service"]
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None
    assert all(repr(n) in record.getMessage() for n in names)


async def test_counts_runConcurrentlyWithinABound(tmp_path: Path) -> None:
    class _Slow(_Store):
        running = 0
        peak = 0

        async def count_chunks(self, collection: str, namespace: str) -> int:
            self.running += 1
            self.peak = max(self.peak, self.running)
            await asyncio.sleep(0.001)
            self.running -= 1
            return int(collection.removeprefix("c"))

    store = _Slow([CollectionMeta(name=f"c{i:02}") for i in range(30)])

    entries = await _list(CollectionsService(store, _config(tmp_path), _state_store(tmp_path)))

    assert 1 < store.peak <= 8
    assert {n: e.chunk_count for n, e in entries.items()} == {f"c{i:02}": i for i in range(30)}


async def test_list_readsStateOnce_countsOnlyStored(tmp_path: Path) -> None:
    store = _Store([CollectionMeta(name="one"), CollectionMeta(name="two"), CollectionMeta(name="hidden", namespace="alice")])
    state_store = _state_store(tmp_path)
    service = CollectionsService(store, _config(tmp_path, tmp_path / "cfg_a", tmp_path / "cfg_b"), state_store)

    entries = await _list(service)

    assert sorted(entries) == ["cfg_a", "cfg_b", "one", "two"]
    assert state_store.reads == 1
    assert sorted(store.chunk_calls) == [("one", "default"), ("two", "default")]
    assert sorted(store.doc_calls) == ["one", "two"]


async def test_list_entryValuesByOrigin(tmp_path: Path) -> None:
    synced_dir = tmp_path / "synced"
    rows = [
        CollectionMeta(
            name="synced",
            description="about",
            description_source="generated",
            description_status="ok",
            doc_count=99,
            chunk_count=999,
            active_embedding_model="pinned-model",
            pending_embedding_model="next-model",
            needs_reindex=True,
            last_indexed=STAMP,
            last_described=STAMP,
        ),
        CollectionMeta(name="direct", last_indexed=STAMP),
    ]
    store = _Store(rows, chunks={"synced": 7, "direct": 3}, docs={"synced": 2, "direct": 1})
    service = CollectionsService(
        store, _config(tmp_path, synced_dir, tmp_path / "missing"), _state_store(tmp_path, synced=IndexingStatus.DONE)
    )

    entries = await _list(service)

    assert entries["missing"] == CollectionRecord(
        name="missing",
        path=str(tmp_path / "missing"),
        namespace="default",
        description="",
        description_source=None,
        description_status=None,
        doc_count=0,
        chunk_count=0,
        status=CollectionStatus.NOT_YET_INDEXED,
        searchable=False,
        active_embedding_model="global-model",
        pending_embedding_model=None,
        needs_reindex=False,
        last_indexed=None,
        last_described=None,
    )
    assert entries["synced"] == CollectionRecord(
        name="synced",
        path=str(synced_dir),
        namespace="default",
        description="about",
        description_source="generated",
        description_status="ok",
        doc_count=2,
        chunk_count=7,
        status=CollectionStatus.DONE,
        searchable=True,
        active_embedding_model="pinned-model",
        pending_embedding_model="next-model",
        needs_reindex=True,
        last_indexed="2026-01-02T03:04:05+00:00",
        last_described="2026-01-02T03:04:05+00:00",
    )
    direct = entries["direct"]
    assert direct.description == ""
    assert (direct.status, direct.path, direct.searchable) == (CollectionStatus.INDEXED, "", True)
    assert direct.last_indexed == "2026-01-02T03:04:05+00:00"
    assert (direct.doc_count, direct.chunk_count) == (1, 3)


async def test_list_descriptionStatusTakesTheOverlay(tmp_path: Path) -> None:
    overlay = SimpleNamespace(overlay_status=lambda collection, stored: "pending" if collection == "busy" else stored)
    store = _Store([CollectionMeta(name="busy"), CollectionMeta(name="idle")])
    service = CollectionsService(store, _config(tmp_path), _state_store(tmp_path), description_lifecycle=overlay)

    entries = await _list(service)

    assert entries["busy"].description_status == "pending"
    assert entries["idle"].description_status is None


async def test_list_metadataReadFailure_isMetadataStoreError(tmp_path: Path) -> None:
    service = CollectionsService(_Store([], fail_meta=True), _config(tmp_path, tmp_path / "cfg"), _state_store(tmp_path))

    with pytest.raises(ServiceError) as caught:
        await service.list(DEFAULT)

    assert caught.value.kind == ServiceErrorKind.METADATA_STORE_ERROR
    assert "secret" not in caught.value.detail


async def test_factory_missingConfigAndStateStore() -> None:
    store = _Store([CollectionMeta(name="one")], chunks={"one": 2})

    for service in (
        build_collections_service(store),
        build_collections_service_from_state(SimpleNamespace(search_store=store)),
    ):
        entry = (await _list(service))["one"]
        assert (entry.status, entry.path, entry.active_embedding_model) == (CollectionStatus.INDEXED, "", "")


async def test_factory_fromStateReadsTheStateAfreshOnEveryCall() -> None:
    state = SimpleNamespace(search_store=_Store([CollectionMeta(name="old")]))
    first = build_collections_service_from_state(state)

    state.search_store = _Store([CollectionMeta(name="new")])
    second = build_collections_service_from_state(state)

    assert first is not second
    assert list(await _list(first)) == ["old"]
    assert list(await _list(second)) == ["new"]


async def test_detail_visibility_followsListRule(tmp_path: Path) -> None:
    rows = [
        CollectionMeta(
            name="stored",
            reindex_job_id="job-1",
            centroid=[0.1],
            default_ttl_seconds=60,
            schema_version=3,
            last_indexed=STAMP,
        ),
        CollectionMeta(name="theirs", namespace="alice"),
    ]
    store = _Store(rows, chunks={"stored": 4}, docs={"stored": 2}, acl={"stored": (1, 3)})
    service = CollectionsService(store, _config(tmp_path, tmp_path / "cfg", tmp_path / "theirs"), _state_store(tmp_path))

    stored = await service.detail(DEFAULT, "stored")

    assert stored == CollectionDetailRecord(
        name="stored",
        path="",
        namespace="default",
        description="",
        description_source=None,
        description_status=None,
        doc_count=2,
        chunk_count=4,
        status=CollectionStatus.INDEXED,
        searchable=True,
        active_embedding_model="global-model",
        pending_embedding_model=None,
        needs_reindex=False,
        last_indexed="2026-01-02T03:04:05+00:00",
        last_described=None,
        reindex_job_id="job-1",
        centroid_present=True,
        acl_protected_count=1,
        acl_open_count=3,
        default_ttl_seconds=60,
        schema_version=3,
    )

    store.chunk_calls.clear()
    store.doc_calls.clear()
    store.acl_calls.clear()
    configured = await service.detail(DEFAULT, "cfg")
    assert configured is not None
    assert (configured.path, configured.searchable, configured.status) == (
        str(tmp_path / "cfg"),
        False,
        CollectionStatus.NOT_YET_INDEXED,
    )
    assert (configured.reindex_job_id, configured.centroid_present, configured.default_ttl_seconds) == (None, False, None)
    assert (configured.acl_protected_count, configured.acl_open_count, configured.schema_version) == (0, 0, 0)
    assert (store.chunk_calls, store.doc_calls, store.acl_calls) == ([], [], [])

    # Another namespace's row hides the name, also when a configured folder has it; so does the non-default namespace.
    assert await service.detail(DEFAULT, "theirs") is None
    assert await service.detail(ALICE, "cfg") is None
    assert await service.detail(ALICE, "stored") is None
    assert await service.detail(DEFAULT, "unknown") is None
    theirs = await service.detail(ALICE, "theirs")
    assert theirs is not None
    assert (theirs.namespace, theirs.path) == ("alice", str(tmp_path / "theirs"))


@pytest.mark.parametrize("name", ["bad name", "a/b", "x" * 65, ""])
async def test_detail_visibility_followsListRule_invalidName(tmp_path: Path, name: str) -> None:
    store = _Store([])
    service = CollectionsService(store, _config(tmp_path), _state_store(tmp_path))

    assert await service.detail(DEFAULT, name) is None

    assert (store.meta_calls, store.all_meta_calls, store.chunk_calls, store.doc_calls, store.acl_calls) == (
        [],
        0,
        [],
        [],
        [],
    )


async def test_detail_visibility_followsListRule_invalidNamedConfiguredFolder(tmp_path: Path) -> None:
    long_name = "x" * 65
    store = _Store([])
    service = CollectionsService(store, _config(tmp_path, tmp_path / long_name), _state_store(tmp_path))

    record = await service.detail(DEFAULT, long_name)

    assert record is not None
    assert (record.path, record.searchable) == (str(tmp_path / long_name), False)
    assert (store.meta_calls, store.all_meta_calls) == ([], 0)


async def test_detail_visibility_followsListRule_metadataFailure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    service = CollectionsService(_Store([], fail_meta=True), _config(tmp_path), _state_store(tmp_path))

    with (
        caplog.at_level(logging.ERROR, logger="archon_search.services.collections_service"),
        pytest.raises(ServiceError) as caught,
    ):
        await service.detail(DEFAULT, "one")

    assert caught.value.kind == ServiceErrorKind.METADATA_STORE_ERROR
    assert "secret" not in caught.value.detail
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)


@pytest.mark.parametrize(
    ("failing", "expected"),
    [
        ("fail_chunks", (0, 2, 1, 3)),
        ("fail_docs", (4, 0, 1, 3)),
        ("fail_acl", (4, 2, 0, 0)),
        ("state", (4, 2, 1, 3)),
    ],
)
async def test_detail_countAclStateFailures_fallBack(
    tmp_path: Path, failing: str, expected: tuple[int, int, int, int]
) -> None:
    state_store = _state_store(tmp_path)
    if failing == "state":
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / ".indexing_state.json").write_bytes(b"{not json")
    failures = {} if failing == "state" else {failing: frozenset({"one"})}
    store = _Store(
        [CollectionMeta(name="one", chunk_count=9)],
        chunks={"one": 4},
        docs={"one": 2},
        acl={"one": (1, 3)},
        **failures,
    )

    record = await CollectionsService(store, _config(tmp_path), state_store).detail(DEFAULT, "one")

    assert record is not None
    assert (record.chunk_count, record.doc_count, record.acl_protected_count, record.acl_open_count) == expected
    assert record.status == CollectionStatus.INDEXED


async def test_detail_ownershipError_skipsAclStats(tmp_path: Path) -> None:
    class _Recreated(_Store):
        async def count_chunks(self, collection: str, namespace: str) -> int:
            raise CollectionOwnershipError(collection, namespace)

    row = CollectionMeta(name="moved", chunk_count=5, last_indexed=STAMP)
    store = _Recreated([row], docs={"moved": 8}, acl={"moved": (2, 2)})

    service = CollectionsService(store, _config(tmp_path), _state_store(tmp_path))
    for record in (
        await service.detail(DEFAULT, "moved"),
        await service.detail_of("moved", row, lifecycle_overlay=True),
    ):
        assert record is not None
        assert (record.doc_count, record.chunk_count, record.acl_protected_count, record.acl_open_count) == (0, 0, 0, 0)
    assert store.acl_calls == []
    assert store.doc_calls == []


async def test_detail_countsOneCollection_readsStateOnce(tmp_path: Path) -> None:
    store = _Store([CollectionMeta(name="one"), CollectionMeta(name="two"), CollectionMeta(name="three")])
    state_store = _state_store(tmp_path, one=IndexingStatus.DONE)
    service = CollectionsService(store, _config(tmp_path, tmp_path / "cfg"), state_store)

    record = await service.detail(DEFAULT, "one")

    assert record is not None
    assert record.status == CollectionStatus.DONE
    assert state_store.reads == 1
    assert store.chunk_calls == [("one", "default")]
    assert store.doc_calls == ["one"]
    assert store.acl_calls == ["one"]


@pytest.mark.parametrize("overlaid", ["pending", "failed"])
async def test_detailOf_noVisibilityCheck_overlayPerCall(tmp_path: Path, overlaid: str) -> None:
    overlay = SimpleNamespace(overlay_status=lambda collection, stored: overlaid)
    generated = CollectionMeta(name="gen", description_source="generated", description_status="ok")
    manual = CollectionMeta(name="man", description_source="manual", description_status="ok")
    store = _Store([], chunks={"gen": 2}, docs={"gen": 1})
    service = CollectionsService(
        store, _config(tmp_path, tmp_path / "gen"), _state_store(tmp_path), description_lifecycle=overlay
    )

    shown = await service.detail_of("gen", generated, lifecycle_overlay=True)
    stored = await service.detail_of("gen", generated, lifecycle_overlay=False)
    by_hand = await service.detail_of("man", manual, lifecycle_overlay=True)

    assert (shown.description_status, stored.description_status, by_hand.description_status) == (overlaid, "ok", "ok")
    assert (shown.path, shown.chunk_count, shown.doc_count, shown.searchable) == (str(tmp_path / "gen"), 2, 1, True)
    assert (store.meta_calls, store.all_meta_calls) == ([], 0)

    # The read of one collection always takes the overlay.
    store.rows = [generated]
    read = await service.detail(DEFAULT, "gen")
    assert read is not None
    assert read.description_status == overlaid
