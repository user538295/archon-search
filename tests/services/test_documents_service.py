"""``DocumentsService``: list rule order, marker, page cut, visibility and failures; delete rules and error mapping."""
from __future__ import annotations

import base64
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._types import DocumentInfo
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.services.authz import AuthIdentity
from archon_search.services.documents_service import (
    CURSOR_NOT_A_MARKER_DETAIL,
    DocumentsDeleteCommand,
    DocumentsDeleteOutcome,
    DocumentsListCommand,
    DocumentsListOutcome,
    DocumentsService,
)
from archon_search.services.list_limits import LIMIT_OUT_OF_RANGE_DETAIL
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import (
    CollectionOwnershipError,
    DocumentHidden,
    StoreBusyError,
    StoreReadError,
)

pytestmark = pytest.mark.asyncio

_CALLER = AuthIdentity(namespace="default", admin=False)
_DOC_ID = "a" * 64


def _doc(path: str, doc_id: str) -> DocumentInfo:
    return DocumentInfo(doc_id=doc_id, source_path=path, chunk_count=1, indexed_at="2024-01-01T00:00:00+00:00")


def _store(*documents: DocumentInfo, meta: CollectionMeta | None = None) -> MagicMock:
    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta or CollectionMeta(name="col", namespace="default"))
    store.get_all_collections_meta = AsyncMock(return_value=[])
    store.list_documents = AsyncMock(side_effect=lambda *_: list(documents))
    return store


async def _list(store: MagicMock, config: SearchConfig | None = None, caller: AuthIdentity = _CALLER, **command):
    command.setdefault("collection", "col")
    return await DocumentsService(store, config, pipeline=MagicMock()).list(DocumentsListCommand(**command), caller)


async def _refusal(store: MagicMock, **command) -> ServiceError:
    with pytest.raises(ServiceError) as raised:
        await _list(store, **command)
    return raised.value


def _marker(payload: bytes) -> str:
    return "d1." + base64.urlsafe_b64encode(payload).rstrip(b"=").decode()


async def test_documentsService_rulesRunInOrder() -> None:
    store = _store()

    for limit in (0, 201):
        error = await _refusal(store, limit=limit, cursor="garbage")
        assert (error.kind, error.detail) == (ServiceErrorKind.VALIDATION, LIMIT_OUT_OF_RANGE_DETAIL)
    error = await _refusal(store, cursor="garbage")
    assert (error.kind, error.detail) == (ServiceErrorKind.VALIDATION, CURSOR_NOT_A_MARKER_DETAIL)

    assert store.method_calls == []


async def test_documentsService_marker_roundTripAndRefusals() -> None:
    awkward = '/tmp/a b/"q\'uoté"/' + "ő" * 500
    documents = (_doc(awkward, "1"), _doc("/z.md", "2"), _doc("/zz.md", "3"))

    first = await _list(_store(*documents), limit=1)
    marker = first.next_cursor
    assert marker is not None and marker.startswith("d1.")
    assert set(marker) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
    second = await _list(_store(*documents), limit=1, cursor=marker)
    assert [d.doc_id for d in second.items] == ["2"]

    # a position, not a reference: the named document may be gone, or every document may sort before it
    resumed = await _list(_store(*documents[1:]), limit=1, cursor=marker)
    assert [d.doc_id for d in resumed.items] == ["2"]
    past = await _list(_store(*documents), cursor=_marker(b'["/zzz","9"]'))
    assert past == DocumentsListOutcome(items=(), next_cursor=None, total=3)

    canonical = _marker(b'["/a","b"]')
    refused = [
        "",
        "garbage",
        "d1.",
        "d2." + canonical[3:],
        canonical + "=",
        canonical + "\n",
        canonical[:-1] + "+",
        "f" * 64,
        _marker(b"{}"),
        _marker(b'["/a"]'),
        _marker(b'["/a","b","c"]'),
        _marker(b'["/a",1]'),
        _marker(b'["/a", "b"]'),  # not the canonical spelling
        _marker(b'["\\/a","b"]'),
        _marker(b'["\\ud800","b"]'),  # lone surrogate
        _marker(b"\xff"),
        _marker(b"[" * 100_000),
    ]
    store = _store()
    for cursor in refused:
        error = await _refusal(store, cursor=cursor)
        assert (error.kind, error.detail) == (ServiceErrorKind.VALIDATION, CURSOR_NOT_A_MARKER_DETAIL), cursor[:40]
    assert store.method_calls == []


async def test_documentsService_ordersByPathThenDocId() -> None:
    documents = (_doc("/b", "1"), _doc("/a", "9"), _doc("/a", "3"), _doc("/B", "5"))

    seen: list[str] = []
    cursor = None
    while True:
        page = await _list(_store(*documents), limit=1, cursor=cursor)
        assert page.total == 4
        seen += [d.doc_id for d in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break

    assert seen == ["5", "3", "9", "1"]
    exact = await _list(_store(*documents), limit=4)
    assert (len(exact.items), exact.next_cursor, exact.total) == (4, None, 4)


async def test_documentsService_visibility(tmp_path: Path) -> None:
    empty = DocumentsListOutcome(items=(), next_cursor=None, total=0)
    long_name = "n" * 65
    config = SearchConfig(db_path=str(tmp_path / "db"), collections=[str(tmp_path / "folder"), str(tmp_path / long_name)])
    store = _store(_doc("/a", "1"))
    store.get_collection_meta = AsyncMock(return_value=None)

    # never-synced configured folder: empty, no chunk read; invisible to another namespace
    assert await _list(store, config, collection="folder") == empty
    assert await _list(store, config, collection=long_name) == empty
    other = AuthIdentity(namespace="team-b", admin=False)
    assert await _list(store, config, caller=other, collection="folder") is None
    assert await _list(store, config, collection="unknown") is None
    store.list_documents.assert_not_awaited()
    assert long_name not in [call.args[0] for call in store.get_collection_meta.await_args_list]

    owned_by_now = _store()
    owned_by_now.list_documents = AsyncMock(side_effect=CollectionOwnershipError("col", "default"))
    assert await _list(owned_by_now) is None


async def test_documentsService_readFailuresAreMetadataStoreError() -> None:
    no_meta = _store()
    no_meta.get_collection_meta = AsyncMock(side_effect=OSError("/secret/path"))
    no_chunks = _store()
    no_chunks.list_documents = AsyncMock(side_effect=StoreReadError("col"))

    for store in (no_meta, no_chunks):
        error = await _refusal(store)
        assert error.kind is ServiceErrorKind.METADATA_STORE_ERROR
        assert error.detail == "service unavailable: metadata store could not be reached"


async def _delete(
    store: MagicMock,
    pipeline: MagicMock,
    collection: str = "col",
    doc_id: str = _DOC_ID,
    caller: AuthIdentity = _CALLER,
    config: SearchConfig | None = None,
):
    service = DocumentsService(store, config, pipeline=pipeline)
    return await service.delete(DocumentsDeleteCommand(collection, doc_id), caller)


def _pipeline(**delete: object) -> MagicMock:
    pipeline = MagicMock()
    pipeline.delete_document = AsyncMock(**delete)
    return pipeline


async def test_documentsDelete_rulesRunInOrder(tmp_path: Path) -> None:
    pipeline = _pipeline(return_value=2)
    unknown = _store()
    unknown.get_collection_meta = AsyncMock(return_value=None)

    assert await _delete(unknown, pipeline, collection="unknown", doc_id="bad") is None
    assert await _delete(_store(), pipeline, doc_id="bad") == DocumentsDeleteOutcome(deleted=0)
    config = SearchConfig(db_path=str(tmp_path / "db"), collections=[str(tmp_path / "folder")])
    never_synced = DocumentsService(unknown, config, pipeline=pipeline)
    command = DocumentsDeleteCommand("folder", _DOC_ID)
    assert await never_synced.delete(command, _CALLER) == DocumentsDeleteOutcome(deleted=0)
    pipeline.delete_document.assert_not_awaited()

    assert await _delete(_store(), pipeline) == DocumentsDeleteOutcome(deleted=2)
    pipeline.delete_document.assert_awaited_once_with(_DOC_ID, "col", "default", visible_to="default")


async def test_documentsDelete_errorMapping() -> None:
    for raised, kind in (
        (StoreBusyError(timeout_s=1.0), ServiceErrorKind.STORE_BUSY),
        (StoreReadError("col"), ServiceErrorKind.METADATA_STORE_ERROR),
    ):
        with pytest.raises(ServiceError) as error:
            await _delete(_store(), _pipeline(side_effect=raised))
        assert error.value.kind is kind
    no_meta = _store()
    no_meta.get_collection_meta = AsyncMock(side_effect=OSError("/secret/path"))
    with pytest.raises(ServiceError) as error:
        await _delete(no_meta, _pipeline())
    assert error.value.kind is ServiceErrorKind.METADATA_STORE_ERROR

    assert await _delete(_store(), _pipeline(side_effect=CollectionOwnershipError("col", "default"))) is None
    assert await _delete(_store(), _pipeline(side_effect=DocumentHidden())) == DocumentsDeleteOutcome(deleted=0)


def _no_own_row(*owners: str) -> MagicMock:
    """The caller has no metadata row for the collection; *owners* hold one."""
    store = _store()
    store.get_collection_meta = AsyncMock(return_value=None)
    store.collection_owners = AsyncMock(return_value=set(owners))
    return store


async def test_documentsDelete_adminOwnerChoice(tmp_path: Path) -> None:
    admin = AuthIdentity(namespace="ops", admin=True)
    own = _store()
    own.collection_owners = AsyncMock()
    for store, owner in (
        (own, "ops"),
        (_no_own_row("alpha", "default", "zeta"), "default"),
        (_no_own_row("zeta", "beta"), "beta"),
    ):
        pipeline = _pipeline(return_value=1)
        assert await _delete(store, pipeline, caller=admin) == DocumentsDeleteOutcome(deleted=1)
        pipeline.delete_document.assert_awaited_once_with(_DOC_ID, "col", owner, visible_to=None)
    own.collection_owners.assert_not_awaited()

    folders = SearchConfig(db_path=str(tmp_path / "db"), collections=[str(tmp_path / "folder")])
    pipeline = _pipeline()
    nowhere = _no_own_row()
    assert await _delete(nowhere, pipeline, caller=admin) is None
    outcome = await _delete(nowhere, pipeline, collection="folder", caller=admin, config=folders)
    assert outcome == DocumentsDeleteOutcome(deleted=0)
    assert await _delete(nowhere, pipeline, collection="no/such", caller=admin) is None
    assert [call.args for call in nowhere.collection_owners.await_args_list] == [("col",), ("folder",)]

    unreadable = _no_own_row()
    unreadable.collection_owners = AsyncMock(side_effect=OSError("/secret/path"))
    with pytest.raises(ServiceError) as error:
        await _delete(unreadable, pipeline, caller=admin)
    assert error.value.kind is ServiceErrorKind.METADATA_STORE_ERROR

    foreign = _no_own_row("team-b")
    assert await _delete(foreign, pipeline) is None
    foreign.collection_owners.assert_not_awaited()
    pipeline.delete_document.assert_not_awaited()
