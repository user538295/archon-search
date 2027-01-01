"""The store's model switch on a real LanceDB (S17 BE-9, contract C3)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from datetime import timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest
from lancedb.table import AsyncTable, AsyncTags

from archon_search.collection_meta import CollectionMeta
from archon_search.model_switch_store import SWITCH_TAG_PREFIX, Promotion
from archon_search.store import SearchStore

pytestmark = pytest.mark.integration

# Zero retention, so everything untagged and superseded goes; LanceDB warns about exactly that call.
_zero_retention = pytest.mark.filterwarnings(r"ignore:optimize\(cleanup_older_than=0\) removes every version:UserWarning")

_COL = "col"
_JOB = "0f1e2d3c-1111-2222-3333-444455556666"
_OLD = [1.0, 0.0, 0.0, 0.0]
_NEW = [0.0, 0.0, 1.0, 0.0]
_TIME = "2026-01-01T00:00:00.000000Z"


def _row(chunk_id: str, text: str, **extra: object) -> dict:
    return {
        "doc_id": chunk_id[:1] * 64,
        "chunk_id": chunk_id,
        "text": text,
        "vector": _OLD,
        "source_path": f"/tmp/{chunk_id}.txt",
        "indexed_at": _TIME,
        "file_type": "txt",
        "language": "",
        "metadata": "{}",
        "custom_score": None,
        "ingested_by": "cli",
        "updated_at": _TIME,
        "acl": None,
        "expires_at": None,
        "scopes": None,
        **extra,
    }


_ROWS = [
    _row("a-0", "alpha first", scopes=["user:alice"], expires_at="2031-01-01T00:00:00.000000Z", acl=["admins"]),
    _row("b-0", "bravo second"),
]


async def _seed(store: SearchStore, rows: Sequence[dict] = _ROWS) -> None:
    await store.ensure_collection(_COL, embedding_dim=4)
    if rows:
        await (await _table(store)).add(list(rows))
        await store.rebuild_fts_index(_COL)
    await store.update_collection_meta(
        CollectionMeta(
            name=_COL,
            description="about letters",
            description_embedding=[0.5, 0.5, 0.0, 0.0],
            centroid=_OLD,
            centroid_sum=[2.0, 0.0, 0.0, 0.0],
            mutations_since_recompute=3,
            doc_count=2,
            chunk_count=len(rows),
            active_embedding_model="old-model",
            pending_embedding_model="new-model",
            needs_reindex=True,
            reindex_job_id=_JOB,
            default_ttl_seconds=60,
        )
    )


async def _table(store: SearchStore):
    return await store._require_connected().open_table(_COL)


async def _rows(store: SearchStore) -> list[dict]:
    rows = (await (await _table(store)).query().to_arrow()).to_pylist()
    return sorted(rows, key=lambda r: (r["chunk_id"], r["text"]))


async def _tags(store: SearchStore) -> list[str]:
    return list(await (await _table(store)).tags.list())


async def _fts(store: SearchStore, word: str) -> list[str]:
    query = await (await _table(store)).search(word, query_type="fts")
    return [r["chunk_id"] for r in await query.to_list()]


def _vectors(*chunk_ids: str) -> tuple[list[str], np.ndarray]:
    return list(chunk_ids), np.tile(np.asarray(_NEW, dtype=np.float32), (len(chunk_ids), 1))


def _promotion(*, centroid: list[float] | None = _NEW, centroid_sum: list[float] | None = None) -> Promotion:
    return Promotion(_JOB, "new-model", centroid, centroid_sum)


def _promoted(meta: CollectionMeta | None) -> bool:
    assert meta is not None
    return (meta.active_embedding_model, meta.reindex_job_id) == ("new-model", None)


def _unchanged(meta: CollectionMeta | None) -> bool:
    assert meta is not None
    return (meta.active_embedding_model, meta.pending_embedding_model, meta.reindex_job_id) == (
        "old-model",
        "new-model",
        _JOB,
    ) and meta.centroid == _OLD


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    search_store = SearchStore(tmp_path / "db")
    await search_store.connect()
    yield search_store
    await search_store.disconnect()


async def test_switch_vectorsAndRowPromoted_textTagsExpiryAclKept(store: SearchStore) -> None:
    await _seed(store)
    before = await _rows(store)

    assert await store.model_switch.switch_model(
        _COL, *_vectors("a-0", "b-0"), _promotion(centroid_sum=[0.0, 0.0, 2.0, 0.0])
    )

    assert await _rows(store) == [{**row, "vector": _NEW} for row in before]
    meta = await store.get_collection_meta(_COL)
    assert _promoted(meta)
    assert (meta.pending_embedding_model, meta.needs_reindex) == (None, False)
    assert (meta.centroid, meta.centroid_sum, meta.mutations_since_recompute) == (_NEW, [0.0, 0.0, 2.0, 0.0], 0)
    assert meta.description_embedding is None and meta.needs_recompute
    assert (meta.description, meta.default_ttl_seconds, meta.doc_count) == ("about letters", 60, 2)
    assert await _tags(store) == []
    assert await _fts(store, "bravo") == ["b-0"]
    indices = await (await _table(store)).list_indices()
    stats = await (await _table(store)).index_stats(indices[0].name)
    assert stats.num_unindexed_rows == 0
    assert store.model_switch.switch_sequence(_COL.upper()) == 2


@pytest.mark.parametrize("with_table", [True, False])
async def test_switch_noChunks_onlyRowPromoted(store: SearchStore, with_table: bool) -> None:
    await _seed(store, rows=())
    if not with_table:
        await store._require_connected().drop_table(_COL)

    assert await store.model_switch.switch_model(_COL, *_vectors(), _promotion(centroid=None))

    meta = await store.get_collection_meta(_COL)
    assert _promoted(meta)
    assert meta.centroid is None


async def test_switch_rowNotPointingToJob_changesNothing(store: SearchStore) -> None:
    await _seed(store)
    before = await _rows(store)

    assert not await store.model_switch.switch_model(
        _COL, *_vectors("a-0", "b-0"), Promotion("another-job", "new-model", _NEW, None)
    )

    assert await _rows(store) == before
    assert _unchanged(await store.get_collection_meta(_COL))


async def test_switch_rowWriteFails_oldVectorsBack_afterRowLanded_newKept(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(store)
    before = await _rows(store)
    during: list[int] = []

    async def fail(*_args: object) -> None:
        during.append(store.model_switch.switch_sequence(_COL))
        assert [r["vector"] for r in await _rows(store)] == [_NEW, _NEW], "the vectors were committed first"
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(store.model_switch, "_write_promoted_row", fail)
        assert not await store.model_switch.switch_model(_COL, *_vectors("a-0", "b-0"), _promotion())

    assert during == [1]
    assert store.model_switch.switch_sequence(_COL) == 2
    assert await _rows(store) == before
    assert _unchanged(await store.get_collection_meta(_COL))
    assert await _tags(store) == []

    write_row = store.model_switch._write_promoted_row

    async def fail_after_landing(*args: object) -> None:
        await write_row(*args)
        raise OSError("failed after the row")

    monkeypatch.setattr(store.model_switch, "_write_promoted_row", fail_after_landing)
    assert await store.model_switch.switch_model(_COL, *_vectors("a-0", "b-0"), _promotion())

    assert [r["vector"] for r in await _rows(store)] == [_NEW, _NEW]
    assert _promoted(await store.get_collection_meta(_COL))
    assert await _tags(store) == []


@pytest.mark.parametrize(
    ("chunk_ids", "matrix"),
    [
        pytest.param(*_vectors("a-0"), id="a-row-without-vector"),
        pytest.param(["a-0", "b-0"], np.ones((2, 1), dtype=np.float32), id="other-dimension"),
        pytest.param(["a-0", "b-0"], np.ones((2, 4), dtype=np.float64), id="not-float32"),
        pytest.param(["a-0", "b-0"], np.ones((1, 4), dtype=np.float32), id="fewer-vectors-than-ids"),
        pytest.param(["a-0", "b-0"], np.ones(8, dtype=np.float32), id="not-a-matrix"),
    ],
)
async def test_switch_unusableVectors_oldKept(store: SearchStore, chunk_ids: list[str], matrix: np.ndarray) -> None:
    await _seed(store)
    before = await _rows(store)

    assert not await store.model_switch.switch_model(_COL, chunk_ids, matrix, _promotion())

    assert await _rows(store) == before
    assert _unchanged(await store.get_collection_meta(_COL))
    assert await _tags(store) == []


async def test_switch_packedMatrix_handedToArrowWithoutCopy(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(store)
    chunk_ids, matrix = _vectors("a-0", "b-0")
    sources: list[pa.Table] = []
    build = pa.table

    def capture(*args: object, **kwargs: object) -> pa.Table:
        table = build(*args, **kwargs)
        if table.column_names == ["chunk_id", "vector"]:
            sources.append(table)
        return table

    monkeypatch.setattr(pa, "table", capture)

    assert await store.model_switch.switch_model(_COL, chunk_ids, matrix, _promotion())

    assert sources[0].column("vector").chunk(0).values.buffers()[1].address == matrix.ctypes.data


async def _refuse_delete(*_args: object) -> None:
    raise OSError("tag store down")


@pytest.mark.parametrize("failing_step", ["_commit_vectors", "_write_promoted_row"])
async def test_switch_failedAndRestorePointNotDropped_raises(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch, failing_step: str
) -> None:
    await _seed(store)
    before = await _rows(store)

    async def fail(*_args: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(store.model_switch, failing_step, fail)
        patched.setattr(AsyncTags, "delete", _refuse_delete)
        with pytest.raises(OSError, match="tag store down"):
            await store.model_switch.switch_model(_COL, *_vectors("a-0", "b-0"), _promotion())

    assert await _rows(store) == before
    assert await _tags(store) == [SWITCH_TAG_PREFIX + _JOB]


async def test_switch_landedOrStaleTagNotDropped_isNoError(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(store)
    monkeypatch.setattr(AsyncTags, "delete", _refuse_delete)

    assert await store.model_switch.switch_model(_COL, *_vectors("a-0", "b-0"), _promotion())
    assert await store.model_switch.settle(_COL)

    assert [r["vector"] for r in await _rows(store)] == [_NEW, _NEW]


async def test_settle_landedSwitchCutBeforeTagDrop_keptAndReported(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(store)
    write_row = store.model_switch._write_promoted_row

    async def killed_after_row(*args: object) -> None:
        await write_row(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(store.model_switch, "_write_promoted_row", killed_after_row)
        with pytest.raises(KeyboardInterrupt):
            await store.model_switch.switch_model(_COL, *_vectors("a-0", "b-0"), _promotion())

    assert await store.model_switch.settle(_COL) is True

    assert [r["vector"] for r in await _rows(store)] == [_NEW, _NEW]
    assert await _tags(store) == []
    assert await store.model_switch.settle(_COL) is False


async def test_settle_staleTagRestoresNothing_fullTextWorksAfterRestore(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(store)
    before = await _rows(store)

    # A switch that stopped between the vector commit and the row write, as a killed server leaves it.
    async def killed(*_args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(store.model_switch, "_write_promoted_row", killed)
        with pytest.raises(KeyboardInterrupt):
            await store.model_switch.switch_model(_COL, *_vectors("a-0", "b-0"), _promotion())
    assert await _tags(store) == [SWITCH_TAG_PREFIX + _JOB]
    sequence = store.model_switch.switch_sequence(_COL)

    assert await store.model_switch.settle(_COL) is False

    assert await _rows(store) == before
    assert await _tags(store) == []
    assert await _fts(store, "alpha") == ["a-0"]
    assert store.model_switch.switch_sequence(_COL) == sequence + 2

    # A tag of a job the row no longer points to: the table keeps what was written after it.
    table = await _table(store)
    await table.tags.create(SWITCH_TAG_PREFIX + "finished-job", await table.version())
    await table.add([_row("c-0", "charlie third")])

    await store.model_switch.settle(_COL)

    assert [r["chunk_id"] for r in await _rows(store)] == ["a-0", "b-0", "c-0"]
    assert await _tags(store) == []
    assert store.model_switch.switch_sequence(_COL) == sequence + 2


async def test_switch_sharedChunkId_allRowsGetNewVector(store: SearchStore) -> None:
    await _seed(store, rows=[*_ROWS, _row("a-0", "alpha again")])

    texts = [
        entry.chunk_id
        async for batch in store.model_switch.read_chunk_texts(_COL, "default")
        for entry in batch
    ]
    assert sorted(texts) == ["a-0", "b-0"]

    assert await store.model_switch.switch_model(_COL, *_vectors(*texts), _promotion())

    assert [r["vector"] for r in await _rows(store)] == [_NEW, _NEW, _NEW]


@_zero_retention
async def test_switchTag_survivesVersionPruning(store: SearchStore, monkeypatch: pytest.MonkeyPatch) -> None:
    await _seed(store)
    before = await _rows(store)
    commit = store.model_switch._commit_vectors

    async def killed(*args: object) -> None:
        await commit(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(store.model_switch, "_commit_vectors", killed)
    with pytest.raises(KeyboardInterrupt):
        await store.model_switch.switch_model(_COL, *_vectors("a-0", "b-0"), _promotion())
    # Pruning keeps the restore point of a rebuilding collection only (or a quarantined one).
    async with store.lock_for(_COL):
        store.model_switch.mark_rebuilding(_COL)

    versions = len(await (await _table(store)).list_versions())
    await store.prune_versions(timedelta(0))
    assert len(await (await _table(store)).list_versions()) < versions, "the pruning removed untagged versions"
    await store.model_switch.settle(_COL)

    assert await _rows(store) == before


@_zero_retention
async def test_readChunkTexts_oneVersion_survivesWritesCompactionAndPruning(store: SearchStore) -> None:
    await _seed(store)
    for index in range(3):
        await (await _table(store)).add([_row(f"c-{index}", f"later {index}")])
    version = await (await _table(store)).version()
    seen: list[str] = []

    async with aclosing(store.model_switch.read_chunk_texts(_COL, "default", batch_size=1)) as batches:
        async for batch in batches:
            seen.extend(entry.chunk_id for entry in batch)
            if len(seen) == 1:
                await (await _table(store)).add([_row("d-0", "written during the read")])
                await store.prune_versions(timedelta(0))
                pinned = await _table(store)
                await pinned.checkout(version)
                assert (await pinned.query().to_arrow()).num_rows == 5, "the version being read was not pruned"

    assert sorted(seen) == ["a-0", "b-0", "c-0", "c-1", "c-2"]
    assert await _tags(store) == []


async def test_readChunkTexts_closedEarly_dropsItsTag(store: SearchStore) -> None:
    await _seed(store)

    async with aclosing(store.model_switch.read_chunk_texts(_COL, "default", batch_size=1)) as batches:
        await anext(batches)
        assert len(await _tags(store)) == 1

    assert await _tags(store) == []


async def test_settleInterruptedSwitches_pointerRowsOnly_oneFailureDoesNotStopTheOthers(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A row with a reindex pointer is settled: a stale tag of a landed switch is reported, an unfinished switch is
    restored, and a restore that fails quarantines only its own collection. A row without a pointer is not opened."""

    async def killed(*_args: object) -> None:
        raise KeyboardInterrupt

    names = ["broken", "landed", "unfinished", "nopointer"]
    for name in names:
        await store.ensure_collection(name, embedding_dim=4)
        await (await store._require_connected().open_table(name)).add([_row("a-0", "alpha first")])
        await store.update_collection_meta(CollectionMeta(name=name, reindex_job_id=_JOB, chunk_count=1))
    for name in ["broken", "unfinished", "nopointer"]:
        with monkeypatch.context() as patched:
            patched.setattr(store.model_switch, "_write_promoted_row", killed)
            with pytest.raises(KeyboardInterrupt):
                await store.model_switch.switch_model(name, *_vectors("a-0"), _promotion())
    # "landed": a switch whose tag was never dropped, and a later job's pointer on the row.
    table = await store._require_connected().open_table("landed")
    await table.tags.create(SWITCH_TAG_PREFIX + "earlier-job", await table.version())
    await table.add([_row("b-0", "bravo second")])
    await store.update_collection_meta(CollectionMeta(name="nopointer", chunk_count=1))

    restore = AsyncTable.restore

    async def fail_broken(self: AsyncTable, *args: object) -> None:
        if self.name == "broken":
            raise OSError("disk full")
        await restore(self, *args)

    monkeypatch.setattr(AsyncTable, "restore", fail_broken)

    caplog.clear()

    assert await store.model_switch.settle_interrupted_switches() == ["landed"]

    assert len([r for r in caplog.records if r.exc_info and "'broken'" in r.getMessage()]) == 1  # one traceback

    async def vectors(name: str) -> list[list[float]]:
        opened = await store._require_connected().open_table(name)
        return [row["vector"] for row in (await opened.query().to_arrow()).to_pylist()]

    assert [store.model_switch.is_quarantined(name) for name in names] == [True, False, False, False]
    assert await vectors("unfinished") == [_OLD]
    assert await vectors("nopointer") == [_NEW]
