"""BE-4 — MCP ``delete_document`` over HTTP against the real app: refusals, failures and races."""
from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.pipeline import SearchPipeline
from archon_search.services.documents_service import DocumentsService
from archon_search.services.service_error import DOCUMENT_NOT_FOUND_DETAIL
from archon_search.store import SearchStore
from tests.integration.conftest import (
    ingest_doc,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = pytest.mark.integration

_COLLECTION = "be4docs"
_NOT_FOUND_COLLECTION = {"error": f"Collection '{_COLLECTION}' not found", "code": "not_found"}
_NOT_FOUND_DOCUMENT = {"error": DOCUMENT_NOT_FOUND_DETAIL, "code": "not_found"}


@dataclass
class _World:
    client: Any
    key: str
    session: str
    doc_id: str

    def call(self, tool: str, arguments: dict) -> dict:
        return mcp_tool_call(self.client, self.key, self.session, tool, arguments)

    def delete(self) -> dict:
        return self.call("delete_document", {"collection": _COLLECTION, "doc_id": self.doc_id})

    def listed(self) -> list[str]:
        return [item["doc_id"] for item in self.call("list_documents", {"collection": _COLLECTION})["items"]]


@pytest.fixture
def world(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    """A real app where the non-admin key of ``ns-a`` owns one document."""
    key = secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, namespaces={key: "ns-a"}, mcp_enabled=True) as (client, _cfg, _admin):
        ingest_doc(client, _COLLECTION, "alpha text", "/notes/alpha.md", api_key=key)
        result = _World(client, key, mcp_initialize(client, key), "")
        [result.doc_id] = result.listed()
        yield result


@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        ({}, "collection"),
        ({"collection": _COLLECTION, "namespace": "ns-a"}, "namespace"),
        (None, "unauthenticated"),
    ],
    ids=["missing-collection", "extra-namespace", "no-identity"],
)
def test_mcpDeleteDocument_argumentAndIdentityRefusals(
    world: _World, monkeypatch: pytest.MonkeyPatch, arguments: dict | None, named: str
) -> None:
    service = AsyncMock()
    store_delete = AsyncMock()
    with monkeypatch.context() as patched:
        patched.setattr(DocumentsService, "delete", service)
        patched.setattr(SearchStore, "delete_document", store_delete)
        if arguments is None:
            patched.setattr("archon_search.server.mcp.identity_of", lambda _request: None)
            arguments = {"collection": _COLLECTION}
        with pytest.raises(AssertionError, match=f"(?s)returned isError.*{named}"):
            world.call("delete_document", {"doc_id": world.doc_id, **arguments})

    service.assert_not_awaited()
    store_delete.assert_not_awaited()
    assert world.listed() == [world.doc_id]


def test_mcpDeleteDocument_busyAndMetadataFailure(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    store = world.client.app.state.pipeline.store
    with monkeypatch.context() as patched:
        patched.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", 0.05)
        with world.client.portal.wrap_async_context_manager(store.locked_collection(_COLLECTION)):
            busy = world.delete()
    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "get_collection_meta", AsyncMock(side_effect=OSError("/private/meta.lance")))
        unreadable = world.delete()

    assert busy == {"error": "collection is busy with another write; retry later", "code": "store_busy"}
    assert unreadable["code"] == "metadata_store_error"
    assert "/private" not in unreadable["error"]
    assert world.listed() == [world.doc_id]


@pytest.mark.parametrize("recreated", [True, False], ids=["recreated-by-another", "only-removed"])
def test_mcpDeleteDocument_collectionChangedMeanwhile(
    world: _World, monkeypatch: pytest.MonkeyPatch, recreated: bool
) -> None:
    store = world.client.app.state.pipeline.store
    original = SearchPipeline.delete_document

    async def _change_then_delete(pipeline: SearchPipeline, *args: Any, **kwargs: Any) -> int:
        await store.drop_collection(_COLLECTION, namespace="ns-a")
        await store.delete_collection_meta(_COLLECTION, "ns-a")
        if recreated:
            await store.update_collection_meta(CollectionMeta(name=_COLLECTION, namespace="ns-b", doc_count=7))
        return await original(pipeline, *args, **kwargs)

    monkeypatch.setattr(SearchPipeline, "delete_document", _change_then_delete)

    answer = world.delete()

    if recreated:
        assert answer == _NOT_FOUND_COLLECTION
        other = world.client.portal.call(store.get_collection_meta, _COLLECTION, "ns-b")
        assert other.doc_count == 7
    else:
        assert answer == _NOT_FOUND_DOCUMENT
