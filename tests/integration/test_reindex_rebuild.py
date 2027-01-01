"""A model change over a real app: the reindex job rebuilds every vector from the saved text, reads no file, and
switches all at once or not at all (S17 BE-10)."""
from __future__ import annotations

import asyncio
import os
import shutil
import threading
from collections.abc import Callable
from contextlib import aclosing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from archon_search.embedder import ModelEmbedder
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.graph_store import GraphStore
from archon_search.graph_types import GraphMention
from archon_search.progress import IndexingStateStore
from archon_search.services.reindex_service import (
    REINDEX_FAILED_DETAIL,
    SOURCE_FOLDER_UNAVAILABLE_DETAIL,
)
from tests._model_dependent_embedder import model_vector, use_model_dependent_embedder
from tests.integration.conftest import ingest_doc, ingest_file_via_path
from tests.integration.test_reindex_rest_job import _App, _app

pytestmark = pytest.mark.integration

_MODEL_A = "BAAI/bge-small-en-v1.5"  # the configured default
_MODEL_B = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # same size


@pytest.fixture(autouse=True)
def _vectors_tell_models_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    use_model_dependent_embedder(monkeypatch)


def _change_model(app: _App, model: str = _MODEL_B) -> None:
    response = app.client.patch(f"/collections/{app.name}", json={"embedding_model": model}, headers=app.headers)
    assert response.status_code == 200, response.text
    assert response.json()["pending_embedding_model"] == model, response.text


def _rows(app: _App) -> list[dict[str, Any]]:
    async def collect() -> list[dict[str, Any]]:
        async with aclosing(app.store.list_chunks_raw(app.name, "default")) as rows:
            return [row async for row in rows]

    return sorted(app.client.portal.call(collect), key=lambda row: row["chunk_id"])


def _without_vectors(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in row.items() if key != "vector"} for row in rows]


def _assert_vectors_of(model: str, rows: list[dict[str, Any]]) -> None:
    assert rows
    assert [row["vector"] for row in rows] == [model_vector(model, row["text"]) for row in rows]


def _documents(succeeded: int, failed: int) -> dict[str, object]:
    return {"unit": "documents", "succeeded": succeeded, "failed": failed}


def _outcome(job: dict[str, Any]) -> tuple[str, dict[str, object], str | None]:
    return job["status"], job["result"], job["error"]


def _assert_switched(app: _App, model: str) -> None:
    row = app.row()
    assert (row.active_embedding_model, row.pending_embedding_model, row.needs_reindex, row.reindex_job_id) == (
        model, None, False, None,
    )


def _assert_kept(app: _App, before: list[dict[str, Any]], model: str = _MODEL_B) -> None:
    """The old data and model are in use and the change is still pending."""
    assert _rows(app) == before
    row = app.row()
    assert row.active_embedding_model != model
    assert (row.pending_embedding_model, row.needs_reindex, row.reindex_job_id) == (model, True, None)


def test_rebuild_documentsWithoutFiles_emptyCollection_folderRemovedFromConfig(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md", "deleted.md")
        (app.folder / "deleted.md").unlink()
        ingest_doc(app.client, app.name, "Inline text.", "/nowhere/inline.md", api_key=app.api_key)
        outside = tmp_path / "outside.md"
        outside.write_text("# outside\n\nNot in the folder.\n", encoding="utf-8")
        ingest_file_via_path(app.client, app.name, str(outside), api_key=app.api_key)
        before = _rows(app)
        _assert_vectors_of(_MODEL_A, before)
        _change_model(app)

        job = app.finish(app.reindex())

        assert _outcome(job) == ("DONE", _documents(4, 0), None)
        _assert_switched(app, _MODEL_B)
        after = _rows(app)
        _assert_vectors_of(_MODEL_B, after)
        assert _without_vectors(after) == _without_vectors(before)

        # Nothing left to embed, and the folder has left the config file since the change: only the model switches.
        _change_model(app, _MODEL_A)
        app.config.collections.remove(str(app.folder))
        job = app.finish(app.reindex())
        assert _outcome(job) == ("DONE", _documents(4, 0), None)
        _assert_switched(app, _MODEL_A)
        _assert_vectors_of(_MODEL_A, _rows(app))

        app.config.collections.append(str(app.folder))
        _change_model(app)
        app.config.collections.remove(str(app.folder))
        for doc_id in {row["doc_id"] for row in _rows(app)}:
            app.client.portal.call(app.store.delete_document, app.name, doc_id, "default")
        job = app.finish(app.reindex())
        assert _outcome(job) == ("DONE", _documents(0, 0), None)
        _assert_switched(app, _MODEL_B)
        assert _rows(app) == []


class _Gate:
    """Holds a worker thread until the test lets it go."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.open = threading.Event()

    def wait(self) -> None:
        self.entered.set()
        assert self.open.wait(30), "the gate was never opened"


def _hold_embedding(monkeypatch: pytest.MonkeyPatch) -> _Gate:
    gate = _Gate()
    real = ModelEmbedder.encode

    def encode(self: ModelEmbedder, texts: list[str]) -> list[list[float]]:
        if self.model_name == _MODEL_B:
            gate.wait()
        return real(self, texts)

    monkeypatch.setattr(ModelEmbedder, "encode", encode)
    return gate


def _hold_commit(app: _App, monkeypatch: pytest.MonkeyPatch) -> _Gate:
    gate = _Gate()
    switch = app.store.model_switch
    real = switch._commit_vectors

    async def commit(*args: Any) -> None:
        await asyncio.to_thread(gate.wait)
        await real(*args)

    monkeypatch.setattr(switch, "_commit_vectors", commit)
    return gate


def _cancel_while_held(app: _App, gate: _Gate) -> dict[str, Any]:
    response = app.reindex()
    assert response.status_code == 202, response.text
    assert gate.entered.wait(30), "the job never reached the gate"
    cancel = app.client.delete(f"/jobs/{response.json()['job_id']}", headers=app.headers)
    assert (cancel.status_code, cancel.json()["status"]) == (202, "CANCELLING"), cancel.text
    gate.open.set()
    return app.finish(response)


def test_rebuild_cancelBeforeAndDuringSwitch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md")
        _change_model(app)
        before = _rows(app)

        with monkeypatch.context() as patched:
            job = _cancel_while_held(app, _hold_embedding(patched))
        assert _outcome(job) == ("CANCELLED", _documents(0, 0), None)
        _assert_kept(app, before)

        with monkeypatch.context() as patched:
            job = _cancel_while_held(app, _hold_commit(app, patched))
        assert _outcome(job) == ("DONE", _documents(1, 0), None)
        _assert_switched(app, _MODEL_B)
        _assert_vectors_of(_MODEL_B, _rows(app))


def _model_not_ready(app: _App, patched: pytest.MonkeyPatch) -> None:
    patched.setattr(
        app.client.app.state.embedder_cache, "get_or_load", AsyncMock(side_effect=EmbedderNotReadyError("loading"))
    )


def _embedding_fails(_app_: _App, patched: pytest.MonkeyPatch) -> None:
    patched.setattr(ModelEmbedder, "encode", _raising(RuntimeError("inference failed")))


def _disk_full_on_vectors(app: _App, patched: pytest.MonkeyPatch) -> None:
    patched.setattr(app.store.model_switch, "_commit_vectors", AsyncMock(side_effect=OSError(28, "No space left")))


def _disk_full_on_row(app: _App, patched: pytest.MonkeyPatch) -> None:
    patched.setattr(app.store.model_switch, "_write_promoted_row", AsyncMock(side_effect=OSError(28, "No space left")))


def _raising(error: Exception) -> Callable[..., Any]:
    def fail(*_args: object) -> Any:
        raise error

    return fail


def test_rebuild_modelNotReadyEmbedOrDiskFailure_oldDataAndModel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md", "b.md")
        _change_model(app)
        before = _rows(app)

        for fail, counts, error in [
            (_model_not_ready, _documents(0, 0), EMBEDDER_NOT_READY_DETAIL),
            (_embedding_fails, _documents(0, 2), REINDEX_FAILED_DETAIL),
            (_disk_full_on_vectors, _documents(0, 2), REINDEX_FAILED_DETAIL),
            (_disk_full_on_row, _documents(0, 2), REINDEX_FAILED_DETAIL),
        ]:
            with monkeypatch.context() as patched:
                fail(app, patched)
                job = app.finish(app.reindex())
            assert _outcome(job) == ("FAILED", counts, error), fail.__name__
            _assert_kept(app, before)

        assert _outcome(app.finish(app.reindex())) == ("DONE", _documents(2, 0), None)
        _assert_switched(app, _MODEL_B)


def test_rebuild_nextSync_doesNotRereadFolder_editedFilePickedUp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md", "b.md")
        sync = app.client.app.state.collection_sync
        state_store: IndexingStateStore = app.client.app.state.state_store
        app.client.portal.call(sync.sync, [str(app.folder)])
        # A folder synced with a named model: a sync that still saw it after the switch would read every file again.
        app.put_row(active_embedding_model=_MODEL_A)
        entry = state_store.read().collections[app.name]  # type: ignore[union-attr]
        entry.indexed_embedding_model = _MODEL_A
        state_store.update_collection(app.name, entry)
        _change_model(app)
        assert app.finish(app.reindex())["status"] == "DONE"
        assert state_store.read().collections[app.name].indexed_embedding_model == _MODEL_B  # type: ignore[union-attr]
        rebuilt = _rows(app)

        app.client.portal.call(sync.sync_collection, app.name, app.folder)
        assert _rows(app) == rebuilt

        edited = app.folder / "a.md"
        mtime = edited.stat().st_mtime + 10
        edited.write_text("# a\n\nEdited since.\n", encoding="utf-8")
        os.utime(edited, (mtime, mtime))
        app.client.portal.call(sync.sync_collection, app.name, app.folder)

        after = _rows(app)
        _assert_vectors_of(_MODEL_B, after)
        untouched = [row for row in rebuilt if row["source_path"].endswith("b.md")]
        assert [row for row in after if row["source_path"].endswith("b.md")] == untouched
        assert any("Edited since" in row["text"] for row in after)


def test_rebuild_folderMissingOrUnreadable_failedNothingChanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md")
        _change_model(app)
        before = _rows(app)
        failed = ("FAILED", _documents(0, 0), SOURCE_FOLDER_UNAVAILABLE_DETAIL)

        if os.geteuid() != 0:  # root lists any folder
            app.folder.chmod(0)
            try:
                job = app.finish(app.reindex())
            finally:
                app.folder.chmod(0o755)
            assert _outcome(job) == failed
            _assert_kept(app, before)

        shutil.rmtree(app.folder)
        assert _outcome(app.finish(app.reindex())) == failed
        _assert_kept(app, before)


def test_rebuild_graphAndMetadataKept_editedFilesNotPickedUp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        [path] = app.write("a.md")
        pipeline = app.client.app.state.pipeline
        graph = GraphStore(app.config.db_path)

        async def seed() -> None:
            result = await pipeline.ingest_file(
                path, app.name, embedder=pipeline._global_embedder,
                chunk_scopes=["user:alice"], chunk_ttl_seconds=3600,
            )
            assert result.status == "ok", result.error
            table = await app.store._require_connected().open_table(app.name)
            await table.update(updates={"acl": ["admins"]}, where="true")

        app.client.portal.call(seed)
        _change_model(app)
        before = _rows(app)
        mention = GraphMention(entity_id="entity-1", chunk_id=before[0]["chunk_id"], doc_id=before[0]["doc_id"])

        async def mention_chunk() -> None:
            await graph.connect()
            await graph.ensure_graph_tables(app.name, "default")
            await graph.write_mentions(app.name, [mention], "default")

        app.client.portal.call(mention_chunk)
        path.write_text("# a\n\nEdited since.\n", encoding="utf-8")
        app.write("added.md")

        assert _outcome(app.finish(app.reindex())) == ("DONE", _documents(1, 0), None)

        after = _rows(app)
        _assert_vectors_of(_MODEL_B, after)
        assert _without_vectors(after) == _without_vectors(before)
        assert (after[0]["scopes"], after[0]["acl"]) == (["user:alice"], ["admins"])
        assert after[0]["expires_at"] is not None

        async def mentions() -> list[GraphMention]:
            try:
                return await graph.get_mentions_for_entity_ids(app.name, ["entity-1"], "default")
            finally:
                await graph.disconnect()

        assert app.client.portal.call(mentions) == [mention]
