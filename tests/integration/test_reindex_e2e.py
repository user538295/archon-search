"""A re-read reindex end to end, as an agent (MCP) and a REST client see it: the job and its file counts, the reasons a
job fails with, the refusals and the cancel (S17 T-4)."""
from __future__ import annotations

import asyncio
import functools
import os
import threading
import time
from collections.abc import Iterator
from contextlib import aclosing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from archon_search.embedder import ModelEmbedder
from archon_search.sync import path_to_collection_name
from tests.integration.conftest import (
    ingest_file_via_path,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)
from tests.integration.test_reindex_rest_job import _App

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_TERMINAL = {"DONE", "FAILED", "CANCELLED"}
#: Same vector size as the configured default model.
_OTHER_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
_FILES_FAILED = "reindex failed for some files; see the server log for details"
_FOLDER_UNAVAILABLE = "source folder not found or not readable"

needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file without permissions")


class _Agent:
    """An MCP session of one key."""

    def __init__(self, app: _App, token: str) -> None:
        self.app = app
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}
        self.session = mcp_initialize(app.client, token)

    def call(self, tool: str, **arguments: str) -> dict[str, Any]:
        return mcp_tool_call(self.app.client, self.token, self.session, tool, arguments)

    def reindex(self, name: str | None = None) -> dict[str, Any]:
        ticket = self.call("reindex_collection", collection=name or self.app.name)
        assert "job_id" in ticket, ticket
        return ticket

    def finish(self, ticket: dict[str, Any]) -> dict[str, Any]:
        """Follow the job of *ticket* with ``get_job`` to its end."""
        deadline = time.monotonic() + _DEADLINE_SECONDS
        while time.monotonic() < deadline:
            job = self.call("get_job", job_id=ticket["job_id"])
            if job["status"] in _TERMINAL:
                return job
            time.sleep(0.02)
        raise AssertionError(f"job {ticket['job_id']} did not end")


@contextmanager
def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml: str = "") -> Iterator[_App]:
    folder = tmp_path / "docs"
    folder.mkdir()
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=toml) as (client, config, key):
        config.collections.append(str(folder))
        yield _App(client, config, {"Authorization": f"Bearer {key}"}, key, folder, path_to_collection_name(str(folder)))


class _Gate:
    """Holds the *hold_at*-th ``ModelEmbedder.encode`` of a text with *marker*, once armed, until released."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, marker: str, *, hold_at: int = 1) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self._armed = False
        self._seen = 0
        encode = ModelEmbedder.encode

        def held(embedder: ModelEmbedder, texts: list[str]) -> list[list[float]]:
            if self._armed and any(marker in text for text in texts):
                self._seen += 1
                if self._seen == hold_at:
                    self.entered.set()
                    self.release.wait(_DEADLINE_SECONDS)
            return encode(embedder, texts)

        monkeypatch.setattr(ModelEmbedder, "encode", held)

    @contextmanager
    def armed(self) -> Iterator[None]:
        self._armed = True
        try:
            yield
        finally:
            self._armed = False
            self.release.set()

    def wait(self) -> None:
        assert self.entered.wait(_DEADLINE_SECONDS), "the job never embedded the marked text"


def _write(folder: Path, name: str, body: str) -> Path:
    path = folder / name
    path.write_text(f"# {path.stem}\n\n{body}\n", encoding="utf-8")
    return path


def _rows(app: _App) -> list[dict[str, Any]]:
    async def collect() -> list[dict[str, Any]]:
        async with aclosing(app.store.list_chunks_raw(app.name, "default")) as rows:
            return [row async for row in rows]

    return sorted(app.client.portal.call(collect), key=lambda row: row["chunk_id"])


def _versions(app: _App) -> dict[str, list[str]]:
    """Per file, the version (``old`` or ``new``) of the text of every stored row."""
    versions: dict[str, list[str]] = {}
    for row in _rows(app):
        versions.setdefault(Path(row["source_path"]).name, []).append("new" if "new text" in row["text"] else "old")
    return versions


def _files(succeeded: int, failed: int) -> dict[str, object]:
    return {"unit": "files", "succeeded": succeeded, "failed": failed}


def _outcome(job: dict[str, Any]) -> tuple[str, dict[str, object], str | None]:
    return job["status"], job["result"], job["error"]


def test_e2e_mcpReindex_doneWithFileCounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _Gate(monkeypatch, "new text")
    with _app(tmp_path, monkeypatch) as app:
        for name in ("a.md", "b.md"):
            ingest_file_via_path(app.client, app.name, str(_write(app.folder, name, "old text")), api_key=app.api_key)
        agent = _Agent(app, app.api_key)
        for name in ("a.md", "b.md"):
            _write(app.folder, name, "new text")

        with gate.armed():
            ticket = agent.reindex()
            # The job is answered at once: its files are still being read.
            gate.wait()
            assert (ticket["status"], ticket["job_type"], ticket["collection"]) == ("PENDING", "reindex", app.name)
            assert agent.call("get_job", job_id=ticket["job_id"])["status"] == "RUNNING"

        assert _outcome(agent.finish(ticket)) == ("DONE", _files(2, 0), None)
        assert _versions(app) == {"a.md": ["new"], "b.md": ["new"]}


@needs_file_permissions
def test_e2e_reindex_missingFolderAndFailingFiles_failedWithReason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    encode = ModelEmbedder.encode

    def failing(embedder: ModelEmbedder, texts: list[str]) -> list[list[float]]:
        if any("cannot be embedded" in text for text in texts):
            raise RuntimeError("embedding failed")
        return encode(embedder, texts)

    monkeypatch.setattr(ModelEmbedder, "encode", failing)
    names = ("embed.md", "good.md", "large.md", "locked.md", "other.md", "write.md")
    with _app(tmp_path, monkeypatch, "[ingest]\nmax_file_mb = 1\n") as app:
        for name in names:
            ingest_file_via_path(app.client, app.name, str(_write(app.folder, name, "old text")), api_key=app.api_key)
        agent = _Agent(app, app.api_key)
        for name in names:
            _write(app.folder, name, "new text")
        _write(app.folder, "embed.md", "new text that cannot be embedded")
        _write(app.folder, "large.md", "new text " * 150_000)
        (app.folder / "locked.md").chmod(0)

        ingest_chunks = app.store.ingest_chunks

        async def failing_write(collection: str, chunks: list[Any], **kwargs: Any) -> Any:
            if Path(chunks[0].source_path).name == "write.md":
                raise RuntimeError("write failed")
            return await ingest_chunks(collection, chunks, **kwargs)

        try:
            with monkeypatch.context() as patched:
                patched.setattr(app.store, "ingest_chunks", failing_write)
                job = agent.finish(agent.reindex())
        finally:
            (app.folder / "locked.md").chmod(0o644)

        assert _outcome(job) == ("FAILED", _files(2, 4), _FILES_FAILED)
        # A file that fails while writing has lost its old rows already; the others that fail keep theirs.
        assert _versions(app) == {
            "embed.md": ["old"], "good.md": ["new"], "large.md": ["old"], "locked.md": ["old"], "other.md": ["new"],
        }

        def missing_and_unlistable(unit: str) -> None:
            rows, meta = _rows(app), app.row()
            expected = ("FAILED", {"unit": unit, "succeeded": 0, "failed": 0}, _FOLDER_UNAVAILABLE)

            gone = app.folder.rename(tmp_path / "gone")
            try:
                assert _outcome(agent.finish(agent.reindex())) == expected
            finally:
                gone.rename(app.folder)

            app.folder.chmod(0)
            try:
                assert _outcome(app.finish(app.reindex())) == expected
            finally:
                app.folder.chmod(0o755)

            assert (_rows(app), app.row()) == (rows, meta)

        missing_and_unlistable("files")

        response = app.client.patch(
            f"/collections/{app.name}", json={"embedding_model": _OTHER_MODEL}, headers=app.headers
        )
        assert response.status_code == 200, response.text
        assert app.row().pending_embedding_model == _OTHER_MODEL
        missing_and_unlistable("documents")


def test_e2e_reindex_refusals_sameOnRestAndMcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _Gate(monkeypatch, "held text")
    # A non-admin key may ingest by path only under the operator's roots.
    with _app(tmp_path, monkeypatch, f"[ingest]\nallowed_roots = ['{tmp_path.resolve()}']\n") as app:
        state = app.client.app.state
        mine = _write(tmp_path, "mine.md", "Text of the default namespace.")
        ingest_file_via_path(app.client, "private", str(mine), api_key=app.api_key)
        create_key = functools.partial(state.key_store.create, "tenant", None, None)
        tenant = _Agent(app, app.client.portal.call(create_key).token)
        admin = _Agent(app, app.api_key)

        def refused(agent: _Agent, name: str, status: int, code: str, detail: str) -> None:
            def state_now() -> Any:
                return state.job_store.list(), app.client.portal.call(app.store.get_all_collections_meta)

            before = state_now()
            answer = agent.call("reindex_collection", collection=name)
            rest = app.client.post(f"/collections/{name}/reindex", headers=agent.headers)

            assert (rest.status_code, rest.json()["detail"]) == (status, detail), rest.text
            assert answer == {"error": detail, "code": code}
            assert state_now() == before

        refused(tenant, "unknown", 404, "not_found", "Collection 'unknown' not found")
        refused(tenant, "private", 404, "not_found", "Collection 'private' not found")
        refused(admin, app.name, 422, "validation_error", "nothing to reindex: this folder has never been indexed")

        loose = _write(tmp_path, "loose.md", "Loose text.")
        ingest_file_via_path(app.client, "loose", str(loose), api_key=tenant.token)
        refused(
            tenant, "loose", 422, "validation_error",
            "nothing to reindex: the collection has no source folder and no pending model change",
        )

        path = _write(app.folder, "a.md", "held text")
        ingest_file_via_path(app.client, app.name, str(path), api_key=tenant.token)
        running = (app.name, 409, "conflict", "reindex already in progress")

        # Pending: held while the model loads, before the job is claimed.
        loading, loaded = threading.Event(), threading.Event()
        load = state.embedder_cache.get_or_load

        async def held_load(model: str) -> Any:
            loading.set()
            await asyncio.to_thread(loaded.wait, _DEADLINE_SECONDS)
            return await load(model)

        with monkeypatch.context() as patched:
            patched.setattr(state.embedder_cache, "get_or_load", held_load)
            try:
                ticket = tenant.reindex()
                assert loading.wait(_DEADLINE_SECONDS), "the job never loaded the model"
                assert tenant.call("get_job", job_id=ticket["job_id"])["status"] == "PENDING"
                refused(tenant, *running)
            finally:
                loaded.set()
        assert tenant.finish(ticket)["status"] == "DONE"

        # Running, then still stopping after a cancel.
        with gate.armed():
            ticket = tenant.reindex()
            gate.wait()
            assert tenant.call("get_job", job_id=ticket["job_id"])["status"] == "RUNNING"
            refused(tenant, *running)
            tenant.call("cancel_job", job_id=ticket["job_id"])
            assert tenant.call("get_job", job_id=ticket["job_id"])["status"] == "CANCELLING"
            refused(tenant, *running)
        assert tenant.finish(ticket)["status"] == "CANCELLED"

        # A non-admin key reindexes a collection it sees, on both interfaces.
        assert _outcome(tenant.finish(tenant.reindex())) == ("DONE", _files(1, 0), None)
        rest = app.client.post(f"/collections/{app.name}/reindex", headers=tenant.headers)
        assert rest.status_code == 202, rest.text
        job = tenant.finish(rest.json())
        assert _outcome(job) == ("DONE", _files(1, 0), None)


def test_e2e_reindex_cancelMidRun_stopsWithCounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Every file holds the marker: the second one read is held, whatever the order of the walk.
    gate = _Gate(monkeypatch, "new text", hold_at=2)
    names = ("a.md", "b.md", "c.md")
    with _app(tmp_path, monkeypatch) as app:
        for name in names:
            ingest_file_via_path(app.client, app.name, str(_write(app.folder, name, "old text")), api_key=app.api_key)
        agent = _Agent(app, app.api_key)
        for name in names:
            _write(app.folder, name, "new text")

        with gate.armed():
            ticket = agent.reindex()
            gate.wait()
            agent.call("cancel_job", job_id=ticket["job_id"])

        assert _outcome(agent.finish(ticket)) == ("CANCELLED", _files(2, 0), None)
        assert sorted(_versions(app).values()) == [["new"], ["new"], ["old"]]
        # The stopped job blocks nothing.
        assert _outcome(agent.finish(agent.reindex())) == ("DONE", _files(3, 0), None)
        assert _versions(app) == {name: ["new"] for name in names}
