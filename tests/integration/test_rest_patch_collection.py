"""REST ``PATCH /collections/{name}`` against the real app: visibility, refusals and failures (roadmap S13)."""
from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from archon_search import constants
from archon_search.server._ingest_lock import STORE_BUSY_DETAIL
from archon_search.services.reindex_service import ReindexService
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import STORE_SCHEMA_VERSION
from tests.integration.conftest import ingest_doc, make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

# Registered models; A and B have 384-dim vectors, which is what the stubbed encoder returns.
_MODEL_A = "BAAI/bge-small-en-v1.5"  # the SearchConfig default
_MODEL_B = "sentence-transformers/all-MiniLM-L6-v2"
_MODEL_OTHER_SIZE = "BAAI/bge-base-en-v1.5"  # 768
_OTHER_KEY = "b" * 64
_NO_FOLDER_DETAIL = (
    "collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed"
)


@contextmanager
def _added_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, files: int) -> Iterator[tuple[Any, dict]]:
    """A real app with the folder ``docs`` of *files* documents added by ``POST /collections/``: ``(client, headers)``."""
    folder = tmp_path / "docs"
    folder.mkdir()
    for index in range(files):
        (folder / f"file{index}.md").write_text(f"# File {index}\n\nSome indexed content.\n" * 6)
    with make_real_app(tmp_path, monkeypatch, namespaces={_OTHER_KEY: "other"}) as (client, _cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        response = client.post("/collections/", json={"path": str(folder)}, headers=headers)
        assert response.status_code == 202, response.text
        wait_for_job_done(client, response.json()["job_id"], what="ingest")
        yield client, headers


def _row(client: Any, name: str = "docs") -> Any:
    return client.portal.call(client.app.state.search_store.get_collection_meta, name, "default")


def test_restPatch_visibleUnconfiguredCollection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        ingest_doc(client, "loose", "a note", str(tmp_path / "note.md"), api_key=api_key)

        response = client.patch("/collections/loose", json={"default_ttl_seconds": 3600}, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["default_ttl_seconds"] == 3600

        response = client.patch("/collections/loose", json={"embedding_model": _MODEL_B}, headers=headers)
        assert (response.status_code, response.json()) == (422, {"detail": _NO_FOLDER_DETAIL})
        assert _row(client, "loose").pending_embedding_model is None


def test_restPatch_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    async def held_reindex(*_args: object, **_kwargs: object) -> None:
        while not release.is_set():
            await asyncio.sleep(0.01)

    monkeypatch.setattr(ReindexService, "_run_reindex", held_reindex)
    with _added_folder(tmp_path, monkeypatch, files=1) as (client, headers):

        def patched(body: dict, name: str = "docs", auth: dict = headers) -> Any:
            return client.patch(f"/collections/{name}", json=body, headers=auth)

        for bound in (1, 2147483647):
            response = patched({"default_ttl_seconds": bound})
            assert response.status_code == 200, response.text
            assert response.json()["default_ttl_seconds"] == bound

        before = _row(client)
        for bad in (True, False, 0, 2147483648):
            assert patched({"default_ttl_seconds": bad}).status_code == 422, bad
        response = patched({"embedding_model": _MODEL_OTHER_SIZE, "default_ttl_seconds": 60})
        assert response.status_code == 422, response.text
        assert response.json()["detail"].startswith("dimension mismatch")

        for name, auth in (
            ("nowhere", headers),
            ("_archon_collection_meta", headers),
            ("docs", {"Authorization": f"Bearer {_OTHER_KEY}"}),
        ):
            response = patched({"default_ttl_seconds": 60}, name, auth)
            assert (response.status_code, response.json()) == (404, {"detail": f"Collection {name!r} not found"})
        assert _row(client) == before

        assert client.post("/collections/docs/reindex", headers=headers).status_code == 202
        try:
            response = patched({"embedding_model": _MODEL_B})
            assert (response.status_code, response.json()) == (
                409,
                {"detail": ServiceError(ServiceErrorKind.REINDEX_IN_PROGRESS).detail},
            )
        finally:
            release.set()


def test_restPatch_folderSwitch_thenSyncEmbedsWithNewModel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        # Configured after the boot: nothing is indexed and no record exists.
        cfg.collections = [str(folder)]
        assert _row(client) is None

        response = client.patch("/collections/docs", json={"embedding_model": _MODEL_OTHER_SIZE}, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["active_embedding_model"] == _MODEL_OTHER_SIZE
        assert response.json()["pending_embedding_model"] is None
        assert _row(client).schema_version == STORE_SCHEMA_VERSION

        (folder / "note.md").write_text("# Note\n\nSome indexed content.\n" * 6)
        response = client.post("/sync", headers=headers)
        assert response.status_code == 202, response.text
        wait_for_job_done(client, response.json()["job_id"], what="sync")

        store = client.app.state.search_store
        assert client.portal.call(store.count_chunks, "docs", "default") > 0
        assert client.portal.call(store.get_stored_vector_dimension, "docs") == 768
        assert _row(client).active_embedding_model == _MODEL_OTHER_SIZE


def test_restPatch_busyAndMetadataErrors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    busy = {"detail": STORE_BUSY_DETAIL, "code": "store_busy"}
    with _added_folder(tmp_path, monkeypatch, files=0) as (client, headers):
        store = client.app.state.search_store
        retry_after = str(math.ceil(constants.INGEST_LOCK_TIMEOUT_S))

        def assert_busy(body: dict) -> None:
            response = client.patch("/collections/docs", json=body, headers=headers)
            assert (response.status_code, response.json()) == (503, busy)
            assert response.headers["Retry-After"] == retry_after

        with client.portal.wrap_async_context_manager(store.collection_writer("docs")):
            assert_busy({"embedding_model": _MODEL_B})
        with monkeypatch.context() as patched:
            patched.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", 0.05)
            with client.portal.wrap_async_context_manager(store.locked_collection("docs")):
                assert_busy({"default_ttl_seconds": 60})
        assert _row(client).default_ttl_seconds is None

        with monkeypatch.context() as patched:
            patched.setattr(store, "get_collection_meta", AsyncMock(side_effect=OSError("disk /secret/path")))
            response = client.patch("/collections/docs", json={"default_ttl_seconds": 60}, headers=headers)
        assert response.status_code == 503, response.text
        assert response.json() == {
            "detail": ServiceError(ServiceErrorKind.METADATA_STORE_ERROR).detail,
            "code": "metadata_store_error",
        }
