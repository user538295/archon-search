"""BE-2 — the document list over a real store: the one uncapped scan, the REST route and the MCP argument check."""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import lancedb
import pytest
from lancedb.table import AsyncTable

from archon_search._types import ChunkRecord
from archon_search.collection_meta import CollectionMeta
from archon_search.store import CollectionOwnershipError, SearchStore, StoreReadError
from tests.integration.conftest import (
    make_real_app,
    mcp_headers,
    mcp_initialize,
)

pytestmark = pytest.mark.integration

_DIM = 4
_APP_DIM = 384
_INDEXED_AT = "2024-01-01T00:00:00+00:00"
_PAST = "2000-01-01T00:00:00+00:00"


def _doc_id(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def _chunk(doc: str, idx: int, path: str, *, dim: int = _DIM, **fields: Any) -> ChunkRecord:
    doc_id = _doc_id(doc)
    return ChunkRecord(
        doc_id=doc_id,
        chunk_id=f"{doc_id}-{idx:06d}",
        text=f"{doc} {idx}",
        vector=[0.1] * dim,
        source_path=path,
        indexed_at=fields.pop("indexed_at", _INDEXED_AT),
        **fields,
    )


@asynccontextmanager
async def _store(db_path: Path):
    store = SearchStore(db_path)
    await store.connect()
    try:
        yield store
    finally:
        await store.disconnect()


async def _seed(
    store: SearchStore, col: str, chunks: list[ChunkRecord], *, namespace: str = "default", dim: int = _DIM
) -> None:
    await store.ensure_collection(col, dim)
    if chunks:
        await store.ingest_chunks(col, chunks, namespace=namespace)
    await store.update_collection_meta(CollectionMeta(name=col, namespace=namespace, active_embedding_model="m"))


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_storeListDocuments_manyChunks_returnsAll(tmp_path: Path) -> None:
    """Far more chunks than a page slot: every document, counted over visible chunks only."""
    chunks = [_chunk(f"doc{n}", i, f"/d/{n}.md") for n in range(4) for i in range(120)]
    chunks += [
        # smallest path and latest time win; scopes are a sorted union
        _chunk("mixed", 0, "/m/b.md", scopes=["z"], indexed_at="2024-03-01T00:00:00+00:00"),
        _chunk("mixed", 1, "/m/a.md", scopes=["a", "z"], indexed_at="2024-02-01T00:00:00+00:00"),
        # hidden from "default": counts for neither path, time, count nor scopes
        _chunk("mixed", 2, "/a/hidden.md", acl=["other"], scopes=["secret"], indexed_at="2025-01-01T00:00:00+00:00"),
        _chunk("hidden", 0, "/h.md", acl=["other"]),
        _chunk("expired", 0, "/x.md", expires_at=_PAST),
        # a null indexed_at counts as "", so it never wins over a stored time
        _chunk("nulltime", 0, "/n.md"),
        _chunk("nulltime", 1, "/n.md", indexed_at=None),
        _chunk("onlynull", 0, "/o.md", indexed_at=None),
    ]
    async with _store(tmp_path / "db") as store:
        await _seed(store, "many", chunks)

        docs = {doc.doc_id: doc for doc in await store.list_documents("many", "default")}

        assert set(docs) == {_doc_id(name) for name in (
            "doc0", "doc1", "doc2", "doc3", "mixed", "expired", "nulltime", "onlynull"
        )}
        assert all(docs[_doc_id(f"doc{n}")].chunk_count == 120 for n in range(4))
        mixed = docs[_doc_id("mixed")]
        assert (mixed.source_path, mixed.indexed_at, mixed.chunk_count, mixed.scopes) == (
            "/m/a.md",
            "2024-03-01T00:00:00+00:00",
            2,
            ["a", "z"],
        )
        assert docs[_doc_id("expired")].chunk_count == 1
        nulltime = docs[_doc_id("nulltime")]
        assert (nulltime.indexed_at, nulltime.chunk_count) == (_INDEXED_AT, 2)
        assert docs[_doc_id("onlynull")].indexed_at == ""

        # tables from before the scopes and acl columns
        table = await store._require_connected().open_table("many")
        await table.drop_columns(["scopes", "acl"])
        legacy = {doc.doc_id: doc for doc in await store.list_documents("many", "default")}
        assert set(legacy) == set(docs) | {_doc_id("hidden")}
        assert all(doc.scopes == [] for doc in legacy.values())


@pytest.mark.asyncio
async def test_storeListDocuments_readFailures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _store(tmp_path / "db") as store:
        assert await store.list_documents("absent", "default") == []
        await _seed(store, "col", [_chunk("a", 0, "/a.md")], namespace="team-a")
        with pytest.raises(CollectionOwnershipError):
            await store.list_documents("col", "team-b")

        db = store._require_connected()
        open_table = db.open_table

        async def _fail_open(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "col":
                raise OSError("boom")
            return await open_table(name, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(db, "open_table", _fail_open)
            with pytest.raises(StoreReadError):
                await store.list_documents("col", "team-a")

        for method in ("schema", "query"):
            _fail_table_method(monkeypatch, "col", method)
            with pytest.raises(StoreReadError):
                await store.list_documents("col", "team-a")
            monkeypatch.undo()


def _fail_table_method(monkeypatch: pytest.MonkeyPatch, table_name: str, method: str) -> None:
    original: Callable[..., Any] = getattr(AsyncTable, method)

    def _fail(self: AsyncTable, *args: Any, **kwargs: Any) -> Any:
        if self.name == table_name:
            raise OSError("boom")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(lancedb.table.AsyncTable, method, _fail)


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


def _get(client: Any, key: str, name: str, **params: Any) -> Any:
    return client.get(f"/collections/{name}/documents", params=params, headers={"Authorization": f"Bearer {key}"})


def _walk(client: Any, key: str, name: str, limit: int) -> list[dict]:
    items: list[dict] = []
    cursor: str | None = None
    while True:
        params = {"limit": limit} if cursor is None else {"limit": limit, "cursor": cursor}
        response = _get(client, key, name, **params)
        assert response.status_code == 200, response.text
        body = response.json()
        items += body["items"]
        cursor = body["next_cursor"]
        if cursor is None:
            assert body["total"] == len(items)
            return items


def test_restDocuments_walkAllPages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # path order is the reverse of the name order; two documents share one path
    paths = {f"doc{n}": f"/p/{9 - n}.md" for n in range(6)} | {"twin1": "/p/0.md", "twin2": "/p/0.md"}
    chunks = [_chunk(name, i, path, dim=_APP_DIM) for name, path in paths.items() for i in range(60)]

    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, key):
        store = client.app.state.search_store
        client.portal.call(lambda: _seed(store, "walk", chunks, dim=_APP_DIM))

        scans: list[str] = []
        query = AsyncTable.query

        def _spy(self: AsyncTable) -> Any:
            scans.append(self.name)
            return query(self)

        with monkeypatch.context() as patch:
            patch.setattr(lancedb.table.AsyncTable, "query", _spy)
            first = _get(client, key, "walk", limit=1)
        assert first.status_code == 200, first.text
        assert scans.count("walk") == 1

        for limit in (1, 3):
            items = _walk(client, key, "walk", limit)
            assert [(item["source_path"], item["doc_id"]) for item in items] == sorted(
                (path, _doc_id(name)) for name, path in paths.items()
            )
            assert {item["chunk_count"] for item in items} == {60}

        unknown = _get(client, key, "no-such")
        assert (unknown.status_code, unknown.json()) == (404, {"detail": "Collection 'no-such' not found"})
        assert _get(client, key, "walk", limit=0).status_code == 422
        assert _get(client, key, "walk", limit=201).status_code == 422
        bad_marker = _get(client, key, "walk", cursor=_doc_id("doc0"))
        assert (bad_marker.status_code, bad_marker.json()) == (
            422,
            {"detail": "cursor is not a document-list marker; restart the listing without a cursor"},
        )

        monkeypatch.setattr(store, "get_collection_meta", AsyncMock(side_effect=OSError("boom")))
        down = _get(client, key, "walk")
        assert (down.status_code, down.json()) == (
            503,
            {
                "detail": "service unavailable: metadata store could not be reached",
                "code": "metadata_store_error",
            },
        )


def test_restDocuments_namesAndChanges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    long_name = "n" * 65
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        store = client.app.state.search_store
        reads: list[str] = []
        get_meta = store.get_collection_meta

        async def _spy(name: str, *args: Any, **kwargs: Any) -> Any:
            reads.append(name)
            return await get_meta(name, *args, **kwargs)

        monkeypatch.setattr(store, "get_collection_meta", _spy)

        assert _get(client, key, long_name).status_code == 404  # S9
        assert long_name not in reads

        cfg.collections.append(str(tmp_path / long_name))  # S10: configured, never synced
        configured = _get(client, key, long_name)
        assert (configured.status_code, configured.json()) == (
            200,
            {"items": [], "next_cursor": None, "total": 0},
        )

        client.portal.call(
            lambda: _seed(store, "churn", [_chunk(n, 0, f"/{n}.md", dim=_APP_DIM) for n in "bdf"], dim=_APP_DIM)
        )
        page = _get(client, key, "churn", limit=1).json()
        assert [item["source_path"] for item in page["items"]] == ["/b.md"]

        client.portal.call(store.delete_document, "churn", _doc_id("b"))
        client.portal.call(lambda: store.ingest_chunks("churn", [_chunk(n, 0, f"/{n}.md", dim=_APP_DIM) for n in "ac"]))
        response = _get(client, key, "churn", limit=10, cursor=page["next_cursor"])
        assert response.status_code == 200, response.text
        body = response.json()
        assert [item["source_path"] for item in body["items"]] == ["/c.md", "/d.md", "/f.md"]
        assert body["total"] == 4


# ---------------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------------


def test_mcpListDocuments_missingCollectionRefused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
        store = client.app.state.search_store
        client.portal.call(lambda: _seed(store, "default", [_chunk("a", 0, "/secret.md", dim=_APP_DIM)], dim=_APP_DIM))
        session = mcp_initialize(client, key)

        response = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_documents", "arguments": {}},
            },
            headers=mcp_headers(key, session),
        )

        assert response.status_code == 200, response.text
        assert '"isError":true' in response.text
        assert "collection" in response.text
        assert "/secret.md" not in response.text
