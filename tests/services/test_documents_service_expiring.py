"""``DocumentsService.list_expiring``: rule order, window, marker, order and paging, visibility and failures (BE-2, C2)."""
from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from lancedb.table import AsyncTable

from archon_search._types import ChunkRecord, ExpiringDocumentInfo, normalize_iso_utc
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.services.authz import AuthIdentity
from archon_search.services.documents_service import (
    CURSOR_NOT_AN_EXPIRING_MARKER_DETAIL,
    WINDOW_DIFFERS_FROM_CURSOR_DETAIL,
    WITHIN_HOURS_OUT_OF_RANGE_DETAIL,
    DocumentsExpiringCommand,
    DocumentsExpiringOutcome,
    DocumentsService,
)
from archon_search.services.list_limits import LIMIT_OUT_OF_RANGE_DETAIL
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import CollectionOwnershipError, SearchStore
from tests.test_store_expiring import _chunk, _doc

pytestmark = pytest.mark.asyncio

_CALLER = AuthIdentity(namespace="default", admin=False)
_OTHER = AuthIdentity(namespace="team-b", admin=False)


def _file(n: int, expires_at: str = "2030-01-01T00:00:00.000000Z") -> ExpiringDocumentInfo:
    return ExpiringDocumentInfo(_doc(n), f"/docs/{n}.md", expires_at, 1, 1, False)


def _mock_store(*files: ExpiringDocumentInfo) -> MagicMock:
    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=CollectionMeta(name="col", namespace="default"))
    store.list_expiring_documents = AsyncMock(side_effect=lambda *_: list(files))
    return store


async def _list(
    store,
    config: SearchConfig | None = None,
    caller: AuthIdentity = _CALLER,
    service: DocumentsService | None = None,
    **command,
) -> DocumentsExpiringOutcome | None:
    command.setdefault("collection", "col")
    service = service or DocumentsService(store, config, pipeline=MagicMock())
    return await service.list_expiring(DocumentsExpiringCommand(**command), caller)


def _marker(payload: bytes, prefix: str = "e1.") -> str:
    return prefix + base64.urlsafe_b64encode(payload).rstrip(b"=").decode()


async def test_listExpiring_rejectsBadInputBeforeStore() -> None:
    store = _mock_store()
    canonical = _marker(b'[72,"d","i"]')
    refused = [
        "",
        "garbage",
        "e1.",
        "e2." + canonical[3:],
        _marker(b'["/a","b"]', "d1."),
        _marker(b'["d","i"]', "d1."),
        "2030-01-01T00:00:00.000000Z::" + "a" * 64,
        canonical + "=",
        canonical + "\n",
        _marker(b'[72, "d","i"]'),  # not the canonical spelling
        _marker(b"{}"),
        _marker(b'[72,"d"]'),
        _marker(b'[72,"d","i","x"]'),
        _marker(b'[true,"d","i"]'),
        _marker(b'[72.0,"d","i"]'),
        _marker(b'["72","d","i"]'),
        _marker(b'[0,"d","i"]'),
        _marker(b'[8761,"d","i"]'),
        _marker(b'[72,1,"i"]'),
        _marker(b'[72,"d",null]'),
        _marker(b'[72,"\\ud800","i"]'),
        _marker(b"\xff"),
        _marker(b"[" * 100_000),
    ]

    async def refusal(**command) -> tuple[ServiceErrorKind, str]:
        with pytest.raises(ServiceError) as raised:
            await _list(store, **command)
        return raised.value.kind, raised.value.detail

    invalid = ServiceErrorKind.VALIDATION
    # the C2 wording, literally
    assert (WITHIN_HOURS_OUT_OF_RANGE_DETAIL, LIMIT_OUT_OF_RANGE_DETAIL) == (
        "within_hours must be between 1 and 8760",
        "limit must be between 1 and 200",
    )
    assert (CURSOR_NOT_AN_EXPIRING_MARKER_DETAIL, WINDOW_DIFFERS_FROM_CURSOR_DETAIL) == (
        "cursor is not an expiring-list marker; restart the listing without a cursor",
        "within_hours differs from the window of the cursor; omit it or restart the listing without a cursor",
    )
    for hours in (0, 8761, True, 1.5):
        assert await refusal(within_hours=hours, limit=0, cursor="garbage") == (invalid, WITHIN_HOURS_OUT_OF_RANGE_DETAIL)
    for limit in (0, 201):
        assert await refusal(within_hours=1, limit=limit, cursor="garbage") == (invalid, LIMIT_OUT_OF_RANGE_DETAIL)
    for cursor in refused:
        got = await refusal(within_hours=1, cursor=cursor)
        assert got == (invalid, CURSOR_NOT_AN_EXPIRING_MARKER_DETAIL), cursor[:40]
    assert await refusal(within_hours=24, cursor=canonical) == (invalid, WINDOW_DIFFERS_FROM_CURSOR_DETAIL)
    assert store.method_calls == []


async def test_listExpiring_window() -> None:
    store = _mock_store(_file(1), _file(2), _file(3))
    service = DocumentsService(store, pipeline=MagicMock())  # long-lived, as the adapters share it

    async def window_read(**command) -> DocumentsExpiringOutcome:
        """One page, its window checked against the clock pair handed to the store."""
        before = normalize_iso_utc(datetime.now(UTC))
        outcome = await _list(store, service=service, limit=1, **command)
        after = normalize_iso_utc(datetime.now(UTC))
        _, _, now, cutoff = store.list_expiring_documents.await_args.args
        # the store compares strings: both ends must be in the stored fixed-width form
        assert (now, cutoff) == (normalize_iso_utc(now), normalize_iso_utc(cutoff))
        assert before <= now <= after  # read per request
        span = datetime.fromisoformat(cutoff) - datetime.fromisoformat(now)
        assert span == timedelta(hours=outcome.within_hours)
        return outcome

    assert (await window_read()).within_hours == 24
    assert (await window_read(within_hours=1)).within_hours == 1
    assert (await window_read(within_hours=8760)).within_hours == 8760

    first = await window_read(within_hours=72)
    marker = first.next_cursor
    assert marker is not None and marker.startswith("e1.")
    assert set(marker) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
    assert (await window_read(cursor=marker, within_hours=72)).within_hours == 72

    # the marker a cursor-only follow-up issues keeps the window too
    second = await window_read(cursor=marker)
    third = await window_read(cursor=second.next_cursor)
    assert (second.within_hours, third.within_hours) == (72, 72)
    assert ([f.doc_id for f in third.items], third.next_cursor, third.total) == ([_doc(3)], None, 3)


async def test_listExpiring_pageSize() -> None:
    store = _mock_store(*(_file(n) for n in range(201)))

    default = await _list(store)
    assert (len(default.items), default.total, default.next_cursor is not None) == (50, 201, True)
    widest = await _list(store, limit=200)
    assert (len(widest.items), widest.total) == (200, 201)


def _in(hours: float) -> str:
    return normalize_iso_utc(datetime.now(UTC) + timedelta(hours=hours))


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    search_store = SearchStore(tmp_path / "db")
    await search_store.connect()
    try:
        yield search_store
    finally:
        await search_store.disconnect()


async def _seed(store: SearchStore, chunks: list[ChunkRecord], name: str = "col") -> None:
    await store.ensure_collection(name, embedding_dim=4)
    await store.ingest_chunks(name, chunks, namespace="default", embedding_model="m")


async def _update(store: SearchStore, doc: int, **values: object) -> None:
    table = await store._require_connected().open_table("col")
    await table.update(where=f"doc_id = '{_doc(doc)}'", updates=values)


async def _walk(store: SearchStore, cursor: str | None = None) -> tuple[list[str], set[int]]:
    """The document ids and the ``total`` values of every page from *cursor* on, at limit 1."""
    seen: list[str] = []
    totals: set[int] = set()
    while True:
        page = await _list(store, limit=1, cursor=cursor)
        seen += [f.doc_id for f in page.items]
        totals.add(page.total)
        cursor = page.next_cursor
        if cursor is None:
            return seen, totals


@pytest.mark.integration
async def test_listExpiring_orderAndPaging(store: SearchStore) -> None:
    empty = DocumentsExpiringOutcome(within_hours=24, items=(), next_cursor=None, total=0)
    await _seed(store, [_chunk(9, 0)])
    assert await _list(store) == empty

    tied = _in(2)
    await _seed(
        store,
        [
            _chunk(3, 0, tied, path="/a.md"),
            _chunk(2, 0, tied, path="/z.md"),
            _chunk(5, 0, _in(-1)),
            _chunk(1, 0, _in(10)),
            _chunk(4, 0, _in(40)),
        ],
    )
    order = [_doc(5), _doc(2), _doc(3), _doc(1)]
    assert await _walk(store) == (order, {4})
    whole = await _list(store)
    assert ([f.doc_id for f in whole.items], whole.next_cursor, whole.total) == (order, None, 4)
    assert [f.overdue for f in whole.items] == [True, False, False, False]

    # the marker is after doc 2, which is then removed (cleanup): the next page starts after its position
    first = await _list(store, limit=2)
    table = await store._require_connected().open_table("col")
    await table.delete(f"doc_id = '{_doc(2)}'")
    assert await _walk(store, first.next_cursor) == ([_doc(3), _doc(1)], {3})

    # between two pages: a file enters the window, a shown one moves later, a new one and a newly visible one
    # appear before the marker
    await _seed(store, [_chunk(6, 0, _in(-3), acl=["team-a"])])
    first = await _list(store, limit=2)
    assert [f.doc_id for f in first.items] == [_doc(5), _doc(3)]
    await _update(store, 4, expires_at=_in(20))
    await _update(store, 5, expires_at=_in(15))
    await _update(store, 6, acl=["default"])
    await _seed(store, [_chunk(7, 0, _in(-2))])
    assert await _walk(store, first.next_cursor) == ([_doc(1), _doc(5), _doc(4)], {6})
    assert (await _walk(store))[0] == [_doc(6), _doc(7), _doc(3), _doc(1), _doc(5), _doc(4)]

    past = _marker(f'[24,"{_in(9000)}","{_doc(1)}"]'.encode())
    assert await _list(store, cursor=past) == DocumentsExpiringOutcome(24, (), None, 6)


@pytest.mark.integration
async def test_listExpiring_visibilityAndFailures(
    store: SearchStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(store, [_chunk(1, 0, _in(1))])
    config = SearchConfig(db_path=str(tmp_path / "db"), collections=[str(tmp_path / "folder")])
    reads = AsyncMock(wraps=store.list_expiring_documents)
    monkeypatch.setattr(store, "list_expiring_documents", reads)

    never_ingested = await _list(store, config, collection="folder", within_hours=5)
    assert never_ingested == DocumentsExpiringOutcome(5, (), None, 0)
    assert await _list(store, config, caller=_OTHER, collection="folder") is None
    assert await _list(store, config, collection="unknown") is None
    assert await _list(store, config, collection="no/such") is None
    assert await _list(store, caller=_OTHER) is None
    reads.assert_not_awaited()

    async def fail_read(*_: object, **__: object) -> None:
        raise OSError("/secret/path")

    with monkeypatch.context() as patch:
        patch.setattr(AsyncTable, "count_rows", fail_read)
        with pytest.raises(ServiceError) as raised:
            await _list(store)
    assert raised.value.kind is ServiceErrorKind.METADATA_STORE_ERROR

    with monkeypatch.context() as patch:
        patch.setattr(store, "get_collection_meta", fail_read)
        with pytest.raises(ServiceError) as raised:
            await _list(store)
    assert raised.value.kind is ServiceErrorKind.METADATA_STORE_ERROR

    reads.side_effect = CollectionOwnershipError("col", "default")
    assert await _list(store) is None


@pytest.mark.integration
async def test_listExpiring_removesNothing(store: SearchStore) -> None:
    await _seed(store, [_chunk(1, 0, _in(-100)), _chunk(1, 1), _chunk(2, 0, _in(-1))])
    table = await store._require_connected().open_table("col")

    for _ in range(3):
        outcome = await _list(store, within_hours=1)
        assert [(f.doc_id, f.overdue) for f in outcome.items] == [(_doc(1), True), (_doc(2), True)]

    await table.checkout_latest()
    assert await table.count_rows() == 3


@pytest.mark.integration
async def test_listExpiring_windowOnStoredDates(store: SearchStore) -> None:
    await _seed(
        store,
        [_chunk(1, 0, _in(0.5)), _chunk(2, 0, _in(72)), _chunk(3, 0, _in(2 * 8760)), _chunk(4, 0, _in(-1))],
    )

    narrow = await _list(store, within_hours=1)
    widest = await _list(store, within_hours=8760)

    assert [f.doc_id for f in narrow.items] == [_doc(4), _doc(1)]
    assert [f.doc_id for f in widest.items] == [_doc(4), _doc(1), _doc(2)]


@pytest.mark.integration
async def test_listExpiring_noCeiling(store: SearchStore) -> None:
    bulk = 10_500
    later = _in(10)
    await _seed(store, [_chunk(1, i, later) for i in range(bulk)] + [_chunk(2, 0, _in(1))])

    first = await _list(store, limit=1)
    second = await _list(store, limit=1, cursor=first.next_cursor)

    assert ([f.doc_id for f in first.items], first.total) == ([_doc(2)], 2)
    assert [(f.doc_id, f.expiring_chunk_count, f.chunk_count) for f in second.items] == [(_doc(1), bulk, bulk)]
    assert second.next_cursor is None


@pytest.mark.integration
async def test_listExpiring_markerFromAnotherCollection(store: SearchStore) -> None:
    """The marker carries no collection: another collection's one is a position, not an error."""
    soon, later = _in(2), _in(10)
    await _seed(store, [_chunk(1, 0, soon), _chunk(3, 0, later)])
    await _seed(store, [_chunk(2, 0, soon), _chunk(4, 0, later)], name="other")
    first = await _list(store, limit=1)

    page = await _list(store, collection="other", cursor=first.next_cursor)

    assert ([f.doc_id for f in page.items], page.total) == ([_doc(2), _doc(4)], 2)
