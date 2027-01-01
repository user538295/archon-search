"""Search, explain and writes while a model change rebuilds a collection, over a real app (S17 T-7, S6, S23).

The rebuild is held inside its embedding, so every answer below arrives while the job is still running: a call that
waited for the job would outlast the gate, and the job would not end ``DONE``.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from archon_search.cli.collection import collection as collection_cli
from archon_search.cli.document import document as document_cli
from archon_search.cli.ingest import ingest as ingest_cli
from archon_search.embedder import ModelEmbedder
from archon_search.server.routes_export import OVERWRITE_REFUSED_PREFIX
from archon_search.types import MigrationKind, MigrationSpec
from tests._cli_testclient_bridge import cli_against_app
from tests._model_dependent_embedder import use_model_dependent_embedder
from tests.integration.conftest import ingest_file_via_path, wait_for_job_done
from tests.integration.test_model_change_writer_admission import (
    _app,
    _assert_new_model,
    _mcp,
    _rebuilding,
    _refresh,
)
from tests.integration.test_reindex_rebuild import _MODEL_A, _MODEL_B, _rows
from tests.integration.test_reindex_rest_job import _App

pytestmark = pytest.mark.integration

_OTHER = "other"


@pytest.fixture(autouse=True)
def _vectors_tell_models_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    use_model_dependent_embedder(monkeypatch)


def _add_other_collection(app: _App, tmp_path: Path) -> None:
    note = tmp_path / "note.md"
    note.write_text("# note\n\nLoose.\n", encoding="utf-8")
    ingest_file_via_path(app.client, _OTHER, str(note), api_key=app.api_key)


def _record_encodes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    calls: list[tuple[str, list[str]]] = []
    real = ModelEmbedder.encode

    def encode(self: ModelEmbedder, texts: list[str]) -> list[list[float]]:
        calls.append((self.model_name, list(texts)))
        return real(self, texts)

    monkeypatch.setattr(ModelEmbedder, "encode", encode)
    return calls


def _job_statuses(app: _App) -> list[str]:
    return [job.status.value for job in app.jobs.list() if job.job_id == app.row().reindex_job_id]


def test_e2e_searchAndExplainDuringRebuild_oldDataOldModel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    encodes = _record_encodes(monkeypatch)
    with _app(tmp_path, monkeypatch) as app:
        _add_other_collection(app, tmp_path)
        reads: dict[str, tuple[str, dict[str, Any]]] = {
            "search": ("/search", {"collection": app.name}),
            "with_context": ("/search-with-context", {"collection": app.name}),
            "multi": ("/search", {"collections": [app.name, _OTHER]}),
            "explain": ("/explain", {"collection": app.name}),
            "search_other": ("/search", {"collection": _OTHER}),
            "explain_other": ("/explain", {"collection": _OTHER}),
        }

        def read(name: str, query: str) -> dict[str, Any]:
            path, body = reads[name]
            response = app.client.post(path, json={**body, "query": query}, headers=app.headers)
            assert response.status_code == 200, (name, response.text)
            answer = response.json()
            assert answer["results"], name
            return answer

        def models_of(query: str) -> set[str]:
            return {model for model, texts in encodes if query in texts}

        before = {name: read(name, f"about {name}")["results"] for name in reads}
        stored = _rows(app)
        encodes.clear()

        with _rebuilding(app, monkeypatch) as job:
            for name in reads:
                answer = read(name, f"about {name}")
                assert answer["results"] == before[name], name
                assert answer.get("embedding_model", _MODEL_A) in ("", _MODEL_A), name
                assert models_of(f"about {name}") <= {_MODEL_A}, name
            # A query never seen before cannot come from a cache: it is embedded by the old model now.
            assert read("search", "never asked")["embedding_model"] == _MODEL_A
            assert models_of("never asked") == {_MODEL_A}
            assert _rows(app) == stored
            assert _job_statuses(app) == ["RUNNING"]
        assert job["status"] == "DONE", job

        assert read("search", "asked after")["embedding_model"] == _MODEL_B
        assert models_of("asked after") == {_MODEL_B}


def _stale_schema(app: _App) -> None:
    """Leave the other collection with pending in-place migrations (they touch every table)."""
    row = app.row(_OTHER)
    row.schema_version = 0
    app.client.portal.call(app.store.update_collection_meta, row)


def _export(app: _App) -> str:
    response = app.client.post(f"/collections/{app.name}/export", json={}, headers=app.headers)
    assert response.status_code == 202, response.text
    job = app.finish(response)
    assert job["status"] == "DONE", job
    return job["result"]["archive_path"]


def _assert_import_and_rewrite_refused(app: _App, archive: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def rewrite_pending(*_args: object) -> list[MigrationSpec]:
        return [MigrationSpec(name="rewrite", kind=MigrationKind.REWRITE, description="", introduced_at=0)]

    jobs = app.jobs.list()
    with monkeypatch.context() as patched:
        patched.setattr(app.store, "pending_migrations", rewrite_pending)
        response = app.client.post(
            f"/collections/{app.name}/migrate", json={"backup_confirmed": True}, headers=app.headers
        )
    assert response.status_code == 409, response.text
    assert response.json()["detail"].startswith("reindex in progress")
    assert app.jobs.list() == jobs

    # An import is queued as usual; its job refuses to overwrite the collection.
    body = {"path": archive, "force_overwrite": True}
    job = app.finish(app.client.post(f"/collections/{app.name}/import", json=body, headers=app.headers))
    assert job["status"] == "FAILED", job
    assert job["error"].startswith(OVERWRITE_REFUSED_PREFIX), job


def test_e2e_writesDuringRebuild_storeBusy_succeedAfterJob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("rest.md", "cli.md", "mcp.md")
        _add_other_collection(app, tmp_path)
        _stale_schema(app)
        archive = _export(app)

        doc_ids = {Path(row["source_path"]).stem: row["doc_id"] for row in _rows(app)}
        added = dict(zip(("rest", "cli", "mcp", "dir", "text"), app.write("r.md", "c.md", "m.md", "d.md", "t.md")))
        call = _mcp(app)
        documents = [{"text": "Prepared text.", "source_path": str(tmp_path / "prepared.md")}]
        mcp_writes: list[tuple[str, dict[str, Any]]] = [
            ("ingest_file", {"collection": app.name, "path": str(added["mcp"])}),
            ("ingest_documents", {"collection": app.name, "documents": documents}),
            ("ingest_directory", {"collection": app.name, "path": str(app.folder)}),
            ("delete_document", {"collection": app.name, "doc_id": doc_ids["mcp"]}),
        ]
        rest_writes: dict[str, Callable[[], Any]] = {
            "ingest": lambda: app.client.post(
                "/ingest", json={"collection": app.name, "path": str(added["rest"])}, headers=app.headers
            ),
            "delete": lambda: app.client.delete(
                f"/collections/{app.name}/documents/{doc_ids['rest']}", headers=app.headers
            ),
            "migrate": lambda: app.client.post(f"/collections/{_OTHER}/migrate", json={}, headers=app.headers),
        }

        with cli_against_app(app.client, app.api_key, monkeypatch) as cli:
            cli_writes: list[Callable[[], Any]] = [
                lambda: cli.invoke(ingest_cli, ["--path", str(added["cli"]), "--collection", app.name]),
                lambda: cli.invoke(document_cli, ["delete", app.name, doc_ids["cli"]]),
                lambda: cli.invoke(collection_cli, ["migrate", _OTHER, "--apply"]),
            ]

            with _rebuilding(app, monkeypatch) as job:
                jobs, stored = app.jobs.list(), _rows(app)
                details = []
                for name, write in rest_writes.items():
                    response = write()
                    assert (response.status_code, response.json()["code"]) == (503, "store_busy"), (name, response.text)
                    details.append(response.json()["detail"])
                assert _refresh(app).json()["code"] == "store_busy"
                for write, detail in zip(cli_writes, details, strict=True):
                    result = write()
                    assert result.exit_code == 1, result.output
                    assert detail in result.output, result.output
                for tool, arguments in mcp_writes:
                    assert call(tool, arguments)["code"] == "store_busy", tool
                assert app.jobs.list() == jobs
                assert _rows(app) == stored
                assert app.row(_OTHER).schema_version == 0
                _assert_import_and_rewrite_refused(app, archive, monkeypatch)
                assert _rows(app) == stored
                assert _job_statuses(app) == ["RUNNING"]
            assert job["status"] == "DONE", job

            response = rest_writes["ingest"]()
            assert response.status_code == 202, response.text
            wait_for_job_done(app.client, response.json()["job_id"], what="the REST ingest after the rebuild")
            for name in ("delete", "migrate"):
                response = rest_writes[name]()
                assert response.status_code == 200, (name, response.text)
            assert app.row(_OTHER).schema_version > 0

            ingested = cli_writes[0]()
            assert ingested.exit_code == 0, ingested.output
            job_id = ingested.output.split("Ingest job submitted: ")[1].split(".")[0]
            wait_for_job_done(app.client, job_id, what="the CLI ingest after the rebuild")
            _stale_schema(app)  # or the CLI migrate below would have nothing left to apply
            for write in cli_writes[1:]:
                result = write()
                assert result.exit_code == 0, result.output
            assert app.row(_OTHER).schema_version > 0

            ingest_file, ingest_documents, ingest_directory, delete_document = mcp_writes
            assert call(*ingest_file)["status"] == "ok"
            assert [item["status"] for item in call(*ingest_documents)] == ["ok"]
            assert call(*delete_document)["deleted"] > 0
            directory = call(*ingest_directory)
            assert "code" not in directory, directory

        stored_paths = {Path(row["source_path"]).name for row in _rows(app)}
        # The deleted files stay on disk, so the directory ingest above adds them again.
        assert {"r.md", "c.md", "m.md", "d.md", "prepared.md"} <= stored_paths
        _assert_new_model(app)
