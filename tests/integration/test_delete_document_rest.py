"""BE-5 — ``DELETE /collections/{name}/documents/{doc_id}`` against the real app."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from archon_search.services.service_error import DOCUMENT_NOT_FOUND_DETAIL
from archon_search.store import SearchStore
from tests.integration._delete_world import COLLECTION, World, world_fixture  # noqa: F401 — the `world` fixture

pytestmark = pytest.mark.integration

_UNKNOWN_DOC_ID = "0" * 64


def test_restDeleteDocument_removesAllChunks(world: World) -> None:
    chunks = world.listed()
    assert chunks[world.alpha] > 1
    assert world.searched() == {world.alpha, world.beta}

    response = world.delete(world.alpha)

    assert (response.status_code, response.json()) == (200, {"deleted": chunks[world.alpha]})
    assert world.listed() == {world.beta: chunks[world.beta]}
    assert world.searched() == {world.beta}
    assert world.counts() == (1, chunks[world.beta])

    assert world.delete(world.beta).status_code == 200
    assert world.listed() == {}
    assert world.counts() == (0, 0)


def test_restDeleteDocument_refusals(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    before = world.listed()

    unknown_collection = world.delete(world.alpha, collection="nosuch")
    unknown_document = world.delete(_UNKNOWN_DOC_ID)
    unauthenticated = world.delete(world.alpha, headers={})

    assert (unknown_collection.status_code, unknown_collection.json()) == (
        404,
        {"detail": "Collection 'nosuch' not found"},
    )
    assert (unknown_document.status_code, unknown_document.json()) == (404, {"detail": DOCUMENT_NOT_FOUND_DETAIL})
    assert unauthenticated.status_code == 401
    assert world.listed() == before

    store_delete = AsyncMock()
    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "delete_document", store_delete)
        for malformed in ("abc", "A" * 64, "g" * 64, f"{world.alpha}\n"):
            response = world.delete(malformed)
            assert (response.status_code, response.json()) == (404, {"detail": DOCUMENT_NOT_FOUND_DETAIL}), repr(malformed)
    store_delete.assert_not_awaited()
    assert world.listed() == before


def test_restDeleteDocument_busyAndMetadataFailure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    store = world.client.app.state.pipeline.store
    before = world.listed()
    with monkeypatch.context() as patched:
        patched.setattr("archon_search.constants.INGEST_LOCK_TIMEOUT_S", 0.05)
        patched.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", 0.05)
        with world.client.portal.wrap_async_context_manager(store.locked_collection(COLLECTION)):
            busy = world.delete(world.alpha)
    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "get_collection_meta", AsyncMock(side_effect=OSError("/private/meta.lance")))
        unreadable = world.delete(world.alpha)

    assert (busy.status_code, busy.json()) == (
        503,
        {"detail": "collection is busy with another write; retry later", "code": "store_busy"},
    )
    assert busy.headers["Retry-After"] == "1"
    assert unreadable.status_code == 503
    assert unreadable.json()["code"] == "metadata_store_error"
    assert "/private" not in unreadable.text
    assert world.listed() == before
