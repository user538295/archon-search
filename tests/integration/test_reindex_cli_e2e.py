"""``archon-search collection reindex`` end to end, beside REST and MCP: the same job, the same counts, the same refusals
and what ``--json`` prints (S17 T-5).

The app, its store and pipeline are real; only the models are stubbed.
"""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result

from archon_search.cli import _helpers
from archon_search.cli.collection import collection as collection_cli
from archon_search.embedder import ModelEmbedder
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests._model_dependent_embedder import use_model_dependent_embedder
from tests.integration._collection_helpers import stored_rows
from tests.integration.conftest import ingest_file_via_path
from tests.integration.test_reindex_e2e import (
    _DEADLINE_SECONDS,
    _Agent,
    _app,
    _files,
    _Gate,
    _write,
)
from tests.integration.test_reindex_rest_job import _App

pytestmark = pytest.mark.integration

_FILES_FAILED = "reindex failed for some files; see the server log for details"
_FOLDER_UNAVAILABLE = "source folder not found or not readable"
_NEVER_INDEXED = "nothing to reindex: this folder has never been indexed"
_NOTHING_TO_READ = "nothing to reindex: the collection has no source folder and no pending model change"
_RUNNING = "reindex already in progress"


def _reindex(cli: CliBridge, name: str, *options: str) -> Result:
    return cli.invoke(collection_cli, ["reindex", name, *options])


def _state(app: _App) -> tuple[Any, ...]:
    """The jobs, the collection rows and every stored chunk: what a refused call must leave alone."""
    meta = app.client.portal.call(app.store.get_all_collections_meta)
    chunks = {row.name: _rows(app, row.name) for row in meta}
    return app.jobs.list(), meta, chunks


def _rows(app: _App, name: str) -> list[dict[str, Any]]:
    return sorted(stored_rows(app.client, name), key=lambda row: row["chunk_id"])


def _rest_job(app: _App, job_id: str) -> dict[str, Any]:
    response = app.client.get(f"/jobs/{job_id}", headers=app.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _submitted_job_id(result: Result) -> str:
    return result.stdout.splitlines()[0].removeprefix("Reindex job submitted: ")


def test_e2e_cliReindex_refusalsAndFailedJobs_likeRestAndMcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    use_model_dependent_embedder(monkeypatch)
    encode = ModelEmbedder.encode

    def failing(embedder: ModelEmbedder, texts: list[str]) -> list[list[float]]:
        if any("cannot be embedded" in text for text in texts):
            raise RuntimeError("embedding failed")
        return encode(embedder, texts)

    monkeypatch.setattr(ModelEmbedder, "encode", failing)
    gate = _Gate(monkeypatch, "held text")

    with _app(tmp_path, monkeypatch, "[ingest]\nmax_file_mb = 1\n") as app:
        agent = _Agent(app, app.api_key)
        with cli_against_app(app.client, app.api_key, monkeypatch) as cli:

            def refused(name: str, status: int, code: str, detail: str) -> None:
                before = _state(app)
                rest = app.client.post(f"/collections/{name}/reindex", headers=app.headers)
                mcp = agent.call("reindex_collection", collection=name)
                commands = [_reindex(cli, name), _reindex(cli, name, "--wait")]

                assert (rest.status_code, rest.json()["detail"]) == (status, detail), rest.text
                assert mcp == {"error": detail, "code": code}
                for command in commands:
                    assert (command.exit_code, command.stdout) == (1, ""), command.output
                    assert command.stderr == f"Error: {detail}\n"
                assert _state(app) == before

            # S17: listed, never indexed.
            refused(app.name, 422, "validation_error", _NEVER_INDEXED)
            # S16: no source folder and nothing pending.
            loose = _write(tmp_path, "loose.md", "Loose text.")
            ingest_file_via_path(app.client, "loose", str(loose), api_key=app.api_key)
            refused("loose", 422, "validation_error", _NOTHING_TO_READ)

            names = ("embed.md", "good.md", "large.md", "other.md")
            for name in names:
                path = _write(app.folder, name, "old text")
                ingest_file_via_path(app.client, app.name, str(path), api_key=app.api_key)

            # S20: pending (held while the model loads), then running, then still stopping after a cancel.
            cache = app.client.app.state.embedder_cache
            load = cache.get_or_load
            loading, loaded = threading.Event(), threading.Event()

            async def held_load(model: str) -> Any:
                loading.set()
                await asyncio.to_thread(loaded.wait, _DEADLINE_SECONDS)
                return await load(model)

            with monkeypatch.context() as patched:
                patched.setattr(cache, "get_or_load", held_load)
                try:
                    ticket = agent.reindex()
                    assert loading.wait(_DEADLINE_SECONDS), "the job never loaded the model"
                    assert _rest_job(app, ticket["job_id"])["status"] == "PENDING"
                    refused(app.name, 409, "conflict", _RUNNING)
                finally:
                    loaded.set()
            assert agent.finish(ticket)["status"] == "DONE"

            _write(app.folder, "good.md", "held text")
            with gate.armed():
                ticket = agent.reindex()
                gate.wait()
                assert _rest_job(app, ticket["job_id"])["status"] == "RUNNING"
                refused(app.name, 409, "conflict", _RUNNING)
                agent.call("cancel_job", job_id=ticket["job_id"])
                assert _rest_job(app, ticket["job_id"])["status"] == "CANCELLING"
                refused(app.name, 409, "conflict", _RUNNING)
            assert agent.finish(ticket)["status"] == "CANCELLED"

            def failed_alike(error: str, result: dict[str, object]) -> None:
                rest = app.reindex()
                assert rest.status_code == 202, rest.text
                jobs = [app.finish(rest), agent.finish(agent.reindex())]
                command = _reindex(cli, app.name, "--wait")
                jobs.append(_rest_job(app, _submitted_job_id(command)))

                for job in jobs:
                    assert (job["status"], job["error"], job["result"]) == ("FAILED", error, result)
                assert command.exit_code == 1, command.output
                counts = f"{result['succeeded']} files succeeded, {result['failed']} failed."
                assert f"Job FAILED: {error}\n{counts}\n" in command.stderr
                assert "Reindex complete" not in command.output
                assert app.row().reindex_job_id is None

            # S14: one file fails while embedding, one is too large; the others are rebuilt, those two keep their rows.
            _write(app.folder, "good.md", "new text")
            _write(app.folder, "other.md", "new text")
            _write(app.folder, "embed.md", "new text that cannot be embedded")
            _write(app.folder, "large.md", "new text " * 150_000)
            failed_alike(_FILES_FAILED, _files(2, 2))
            assert {Path(row["source_path"]).name: "new text" in row["text"] for row in _rows(app, app.name)} == {
                "embed.md": False, "good.md": True, "large.md": False, "other.md": True,
            }

            # S13: the folder is gone; nothing changes.
            before = _rows(app, app.name), app.row()
            gone = app.folder.rename(tmp_path / "gone")
            try:
                failed_alike(_FOLDER_UNAVAILABLE, _files(0, 0))
            finally:
                gone.rename(app.folder)
            assert (_rows(app, app.name), app.row()) == before


def test_e2e_reindex_sameFilesAndJobOnRestAndCli_countsPrinted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    use_model_dependent_embedder(monkeypatch)

    with _app(tmp_path, monkeypatch) as app:
        for name in ("a.md", "b.md"):
            ingest_file_via_path(app.client, app.name, str(_write(app.folder, name, "old text")), api_key=app.api_key)
        # Since the last ingest: one file edited, one added in a subfolder.
        _write(app.folder, "a.md", "new text")
        (app.folder / "sub").mkdir()
        _write(app.folder / "sub", "c.md", "added text")

        pipeline = app.client.app.state.pipeline
        ingest_file = pipeline.ingest_file
        read: list[str] = []

        async def recorded(path: Path, *args: Any, **kwargs: Any) -> Any:
            read.append(path.relative_to(app.folder.resolve()).as_posix())
            return await ingest_file(path, *args, **kwargs)

        monkeypatch.setattr(pipeline, "ingest_file", recorded)

        def mark_stale() -> None:
            async def overwrite() -> None:
                table = await app.store._require_connected().open_table(app.name)
                await table.update(updates={"ingested_by": "stale"})

            app.client.portal.call(overwrite)
            read.clear()

        def outcome(job_id: str) -> tuple[Any, ...]:
            """What was read, what is stored and how the job reads, without ids and clock values."""
            job = _rest_job(app, job_id)
            rows = _rows(app, app.name)
            assert "stale" not in {row["ingested_by"] for row in rows}
            stored = [{key: value for key, value in row.items() if key != "indexed_at"} for row in rows]
            shown = {key: job[key] for key in ("job_type", "collection", "status", "result", "error")}
            return sorted(read), stored, shown

        mark_stale()
        response = app.reindex()
        app.finish(response)
        by_rest = outcome(response.json()["job_id"])

        mark_stale()
        with cli_against_app(app.client, app.api_key, monkeypatch) as cli:
            command = _reindex(cli, app.name, "--wait")
        assert command.exit_code == 0, command.output
        job_id = _submitted_job_id(command)
        assert job_id != response.json()["job_id"]
        by_cli = outcome(job_id)

        assert by_cli == by_rest
        files, stored, job = by_rest
        assert files == ["a.md", "b.md", "sub/c.md"]
        assert {(Path(row["source_path"]).name, row["text"].split("\n\n")[-1].strip()) for row in stored} == {
            ("a.md", "new text"), ("b.md", "old text"), ("c.md", "added text"),
        }
        assert job == {
            "job_type": "reindex", "collection": app.name, "status": "DONE", "result": _files(3, 0), "error": None,
        }
        assert command.stdout.endswith(f"Reindex complete for '{app.name}': 3 files succeeded, 0 failed.\n")


def test_e2e_cliReindexJson_successRefusalFailedJob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)

    with _app(tmp_path, monkeypatch) as app:
        for name in ("a.md", "b.md"):
            ingest_file_via_path(app.client, app.name, str(_write(app.folder, name, "old text")), api_key=app.api_key)

        with cli_against_app(app.client, app.api_key, monkeypatch) as cli:

            def ticket_of(*options: str) -> dict[str, Any]:
                """``--json`` without ``--wait``: the ticket, and exit 0 because the job was accepted."""
                command = _reindex(cli, app.name, "--json", *options)
                assert (command.exit_code, command.stderr) == (0, ""), command.output
                return json.loads(command.stdout)

            finished = _Agent(app, app.api_key).finish

            ticket = ticket_of()
            assert (ticket["status"], ticket["job_type"], ticket["collection"]) == ("PENDING", "reindex", app.name)
            assert (ticket["result"], ticket["error"]) == (None, None)
            assert finished(ticket)["status"] == "DONE"

            command = _reindex(cli, app.name, "--json", "--wait")
            assert command.exit_code == 0, command.output
            job = json.loads(command.stdout)
            assert (job["status"], job["result"], job["error"]) == ("DONE", _files(2, 0), None)
            assert job == _rest_job(app, job["job_id"])

            for options in (("--json",), ("--json", "--wait")):
                before = _state(app)
                command = _reindex(cli, "nowhere", *options)
                assert (command.exit_code, command.stdout) == (1, ""), command.output
                assert command.stderr == "Error: Collection 'nowhere' not found\n"
                assert _state(app) == before

            app.folder.rename(tmp_path / "gone")
            ticket = ticket_of()
            assert ticket["status"] == "PENDING"
            assert finished(ticket)["status"] == "FAILED"

            command = _reindex(cli, app.name, "--json", "--wait")
            assert command.exit_code == 1, command.output
            job = json.loads(command.stdout)
            assert (job["status"], job["result"], job["error"]) == ("FAILED", _files(0, 0), _FOLDER_UNAVAILABLE)
            assert job == _rest_job(app, job["job_id"])
            assert f"Job FAILED: {_FOLDER_UNAVAILABLE}\n" in command.stderr
