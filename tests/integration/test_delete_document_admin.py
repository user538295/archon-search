"""BE-8 — an admin key deletes a document of any namespace's collection, under the owner's namespace."""
from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import pytest_asyncio

from archon_search._types import ChunkRecord
from archon_search.config import SearchConfig
from archon_search.description_lifecycle import GenerationKind
from archon_search.graph_store import GraphStore
from archon_search.graph_types import GraphMention
from archon_search.pipeline import SearchPipeline
from archon_search.services.authz import AuthIdentity
from archon_search.services.documents_service import (
    DocumentsDeleteCommand,
    DocumentsDeleteOutcome,
    DocumentsService,
)
from archon_search.store import SearchStore
from tests._description_stubs import fake_lifecycle
from tests.integration._collection_helpers import add_row_for_namespace
from tests.integration.conftest import ingest_doc, make_real_app, make_real_pipeline

pytestmark = pytest.mark.integration

_DIM = 4
_COL = "col"
_SERVICE_LOGGER = "archon_search.services.documents_service"


def _doc_id(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


@pytest.fixture
def lifecycle() -> MagicMock:
    return fake_lifecycle()


@pytest_asyncio.fixture
async def real(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lifecycle: MagicMock
) -> AsyncIterator[tuple[SearchStore, SearchPipeline, GraphStore]]:
    graph = GraphStore(tmp_path / "db")
    await graph.connect()
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch, graph_store=graph)
    monkeypatch.setattr(pipeline, "_description_lifecycle", lifecycle)
    try:
        yield store, pipeline, graph
    finally:
        await store.disconnect()
        await graph.disconnect()


async def _seed(
    store: SearchStore, collection: str, namespace: str, *names: str, acl: list[str] | None = None, chunks: int = 1
) -> None:
    await store.ensure_collection(collection, _DIM, namespace=namespace)
    records = [
        ChunkRecord(
            doc_id=_doc_id(name),
            chunk_id=f"{_doc_id(name)}-{index:06d}",
            text=f"{name} {index}",
            vector=[0.1] * _DIM,
            source_path=f"/d/{name}.md",
            indexed_at="2024-01-01T00:00:00+00:00",
            acl=acl,
        )
        for name in names
        for index in range(chunks)
    ]
    await store.ingest_chunks(collection, records, embedding_model="m", namespace=namespace)


async def _counts(store: SearchStore, namespace: str) -> tuple[int, int]:
    """(doc_count, chunk_count) of the metadata row *namespace* holds."""
    meta = await store.get_collection_meta(_COL, namespace=namespace)
    assert meta is not None
    return meta.doc_count, meta.chunk_count


def _audit_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == _SERVICE_LOGGER and r.levelno == logging.INFO]


def _audit_line(caller: str, owner: str, doc_id: str, deleted: int) -> str:
    return (
        f"delete document: caller_namespace='{caller}' owner_namespace='{owner}' collection='{_COL}' "
        f"doc_id={doc_id} deleted={deleted}"
    )


@pytest.mark.asyncio
async def test_adminDelete_usesOwnerNamespace(
    real: tuple[SearchStore, SearchPipeline, GraphStore], lifecycle: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    store, pipeline, graph = real
    await _seed(store, _COL, "team-b", "hidden", acl=["team-b"], chunks=2)
    await _seed(store, _COL, "team-b", "kept")
    mentions = [GraphMention(entity_id=n, chunk_id=f"{n}-0", doc_id=_doc_id(n)) for n in ("hidden", "kept")]
    await graph.write_mentions(_COL, mentions, ns="team-b")
    tables = (await store._require_connected().list_tables()).tables
    service = DocumentsService(store, pipeline=pipeline)
    admin = AuthIdentity(namespace="default", admin=True)
    command = DocumentsDeleteCommand(_COL, _doc_id("hidden"))
    caplog.set_level(logging.INFO, logger=_SERVICE_LOGGER)

    assert await service.delete(command, admin) == DocumentsDeleteOutcome(deleted=2)

    assert await _counts(store, "team-b") == (1, 1)
    assert [m.doc_id for m in await graph.get_all_mentions(_COL, ns="team-b")] == [_doc_id("kept")]
    lifecycle.request_generation.assert_awaited_once_with(_COL, "team-b", GenerationKind.INGEST)
    assert await store.get_collection_meta(_COL, namespace="default") is None
    assert (await store._require_connected().list_tables()).tables == tables  # no graph table of the admin's either
    assert _audit_lines(caplog) == [_audit_line("default", "team-b", _doc_id("hidden"), 2)]

    assert await service.delete(command, admin) == DocumentsDeleteOutcome(deleted=0)
    assert len(_audit_lines(caplog)) == 1
    lifecycle.request_generation.assert_awaited_once()


@pytest.mark.asyncio
async def test_adminDelete_neverSyncedFolder(
    real: tuple[SearchStore, SearchPipeline, GraphStore], tmp_path: Path
) -> None:
    store, pipeline, _graph = real
    config = SearchConfig(
        db_path=str(tmp_path / "db"), collections=[str(tmp_path / "folder"), str(tmp_path / "leftover")]
    )
    for name in ("leftover", "orphan"):  # tables without a metadata row
        await _seed(store, name, "default", "doc")
        await store.delete_collection_meta(name, "default")
    service = DocumentsService(store, config, pipeline=pipeline)
    admin = AuthIdentity(namespace="ops", admin=True)

    for name in ("folder", "leftover"):
        assert await service.delete(DocumentsDeleteCommand(name, _doc_id("doc")), admin) == DocumentsDeleteOutcome(0)
    assert await service.delete(DocumentsDeleteCommand("orphan", _doc_id("doc")), admin) is None
    for name in ("leftover", "orphan"):
        assert await store.count_chunks(name, "default") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "second", "admin_namespace", "owner"),
    [
        ("default", "ops", "ops", "ops"),
        ("alpha", "default", "ops", "default"),
        ("zeta", "beta", "ops", "beta"),
    ],
    ids=["own-row", "default", "first-sorted"],
)
async def test_adminDelete_legacyTwoNamespaces(
    real: tuple[SearchStore, SearchPipeline, GraphStore],
    caplog: pytest.LogCaptureFixture,
    first: str,
    second: str,
    admin_namespace: str,
    owner: str,
) -> None:
    store, pipeline, _graph = real
    await _seed(store, _COL, first, "by-admin", f"by-{first}", f"by-{second}")
    await add_row_for_namespace(store, _COL, second, "legacy")  # as data from before 2026-08-08 has it
    other = second if owner == first else first
    service = DocumentsService(store, pipeline=pipeline)
    caplog.set_level(logging.INFO, logger=_SERVICE_LOGGER)

    command = DocumentsDeleteCommand(_COL, _doc_id("by-admin"))
    outcome = await service.delete(command, AuthIdentity(namespace=admin_namespace, admin=True))

    assert outcome == DocumentsDeleteOutcome(deleted=1)
    assert (await _counts(store, owner), await _counts(store, other)) == ((2, 2), (3, 3))
    assert {d.doc_id for d in await store.list_documents(_COL, other)} == {
        _doc_id(f"by-{first}"),
        _doc_id(f"by-{second}"),
    }  # the chunk table is shared: gone for both
    cross = [] if owner == admin_namespace else [_audit_line(admin_namespace, owner, _doc_id("by-admin"), 1)]
    assert _audit_lines(caplog) == cross

    for namespace in (first, second):
        before = await _counts(store, namespace)
        command = DocumentsDeleteCommand(_COL, _doc_id(f"by-{namespace}"))
        outcome = await service.delete(command, AuthIdentity(namespace=namespace, admin=False))
        assert outcome == DocumentsDeleteOutcome(deleted=1)
        assert await _counts(store, namespace) == (before[0] - 1, before[1] - 1)
    assert await store.count_chunks(_COL, first) == 0
    assert _audit_lines(caplog) == cross


def test_adminOtherActions_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reach is delete only: the admin still cannot list, search or remove the foreign collection."""
    key = secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, namespaces={key: "ns-a"}) as (client, _cfg, admin_key):
        owner, admin = ({"Authorization": f"Bearer {k}"} for k in (key, admin_key))
        for name in ("alpha", "beta"):
            ingest_doc(client, _COL, f"{name} text about lighthouses", f"/notes/{name}.md", api_key=key)

        def owner_documents() -> list[str]:
            response = client.get(f"/collections/{_COL}/documents", headers=owner)
            assert response.status_code == 200, response.text
            return [item["doc_id"] for item in response.json()["items"]]

        removed, kept = owner_documents()
        assert client.delete(f"/collections/{_COL}/documents/{removed}", headers=admin).status_code == 200

        listed = client.get(f"/collections/{_COL}/documents", headers=admin)
        searched = client.post("/search", json={"query": "lighthouses", "collection": _COL}, headers=admin)
        dropped = client.delete(f"/collections/{_COL}", headers=admin)

        missing = {"detail": f"Collection '{_COL}' not found"}
        assert (listed.status_code, listed.json()) == (404, missing)
        assert (searched.status_code, searched.json()) == (404, {"detail": "collection not found"})
        assert (dropped.status_code, dropped.json()) == (404, missing)
        assert owner_documents() == [kept]
