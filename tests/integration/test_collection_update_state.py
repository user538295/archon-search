"""The model state machine that a collection update keeps, and the size rules on a real store (roadmap S13)."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from archon_search.services.authz import AuthIdentity
from archon_search.services.collections_service import CollectionUpdateCommand
from archon_search.services.container import build_collections_service_from_state
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests.integration.conftest import make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

# Registered models with 384-dim vectors, which is what the stubbed encoder returns.
_MODEL_A = "BAAI/bge-small-en-v1.5"  # the SearchConfig default
_MODEL_B = "sentence-transformers/all-MiniLM-L6-v2"
_MODEL_OTHER_SIZE = "BAAI/bge-base-en-v1.5"  # 768


@contextmanager
def _added_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, files: int) -> Iterator[tuple[Any, str, dict]]:
    """A real app with a folder of *files* documents added by ``POST /collections/``: ``(client, name, headers)``."""
    folder = tmp_path / "docs"
    folder.mkdir()
    for index in range(files):
        (folder / f"file{index}.md").write_text(f"# File {index}\n\nSome indexed content.\n" * 6)
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        response = client.post("/collections/", json={"path": str(folder)}, headers=headers)
        assert response.status_code == 202, response.text
        wait_for_job_done(client, response.json()["job_id"], what="ingest")
        yield client, "docs", headers


def _patch(client: Any, name: str, headers: dict, model: str) -> dict:
    response = client.patch(f"/collections/{name}", json={"embedding_model": model}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _model_state(detail: dict) -> tuple[str, str | None, bool]:
    return detail["active_embedding_model"], detail["pending_embedding_model"], detail["needs_reindex"]


def test_update_keptStateMachine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_chunks, empty = tmp_path / "with-chunks", tmp_path / "empty"
    with_chunks.mkdir()
    empty.mkdir()

    with _added_folder(with_chunks, monkeypatch, files=1) as (client, name, headers):
        assert client.get(f"/collections/{name}", headers=headers).json()["chunk_count"] > 0
        assert _model_state(_patch(client, name, headers, _MODEL_A)) == (_MODEL_A, None, False)
        assert _model_state(_patch(client, name, headers, _MODEL_B)) == (_MODEL_A, _MODEL_B, True)
        assert _model_state(_patch(client, name, headers, _MODEL_B)) == (_MODEL_A, _MODEL_B, True)
        assert _model_state(_patch(client, name, headers, _MODEL_A)) == (_MODEL_A, None, False)

    with _added_folder(empty, monkeypatch, files=0) as (client, name, headers):
        described = client.put(f"/collections/{name}/description", json={"description": "Notes."}, headers=headers)
        assert described.status_code == 200, described.text
        store = client.app.state.search_store
        assert client.portal.call(store.get_collection_meta, name, "default").description_embedding

        assert _model_state(_patch(client, name, headers, _MODEL_B)) == (_MODEL_B, None, False)

        row = client.portal.call(store.get_collection_meta, name, "default")
        assert (row.description_embedding, row.description) == (None, "Notes.")


def test_update_sizeAndStuckSwitch_realStore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    refusal = (
        ServiceErrorKind.VALIDATION,
        f"dimension mismatch: stored vectors have dimension 384, but model {_MODEL_OTHER_SIZE!r} produces dimension 768",
    )
    with _added_folder(tmp_path, monkeypatch, files=1) as (client, name, _headers):
        state = client.app.state
        store = state.search_store
        service = build_collections_service_from_state(state)
        command = CollectionUpdateCommand(collection=name, embedding_model=_MODEL_OTHER_SIZE)
        caller = AuthIdentity(namespace="default", admin=True)

        def refused() -> tuple[ServiceErrorKind, str]:
            with pytest.raises(ServiceError) as raised:
                client.portal.call(service.update, command, caller)
            return raised.value.kind, raised.value.detail

        for document in client.portal.call(store.list_documents, name, "default"):
            client.portal.call(store.delete_document, name, document.doc_id)
        assert client.portal.call(store.count_chunks, name, "default") == 0
        assert refused() == refusal

        row = client.portal.call(store.get_collection_meta, name, "default")
        stuck = replace(row, pending_embedding_model=_MODEL_OTHER_SIZE, needs_reindex=True)
        client.portal.call(store.update_collection_meta, stuck)
        assert refused() == refusal
        assert client.portal.call(store.get_collection_meta, name, "default") == stuck


def test_update_switchWhileRealWriterHoldsCollection_storeBusy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _added_folder(tmp_path, monkeypatch, files=0) as (client, name, _headers):
        state = client.app.state
        store = state.search_store
        service = build_collections_service_from_state(state)
        command = CollectionUpdateCommand(collection=name, embedding_model=_MODEL_B)
        caller = AuthIdentity(namespace="default", admin=True)
        row = client.portal.call(store.get_collection_meta, name, "default")

        with client.portal.wrap_async_context_manager(store.collection_writer(name)):
            with pytest.raises(ServiceError) as raised:
                client.portal.call(service.update, command, caller)
            assert raised.value.kind == ServiceErrorKind.STORE_BUSY
            assert client.portal.call(store.get_collection_meta, name, "default") == row

        detail = client.portal.call(service.update, command, caller)
        assert (detail.active_embedding_model, detail.pending_embedding_model) == (_MODEL_B, None)
