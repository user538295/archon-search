"""Switching a collection's embedding model end to end, and not switching it: the change is asked for and reindexed on
REST, MCP and the CLI, and "search uses the new model" is what a single-collection explain names and what embedded its
query (S17 T-6: S3, S13, S27)."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from archon_search.cli import _helpers
from archon_search.cli.collection import collection as collection_cli
from archon_search.cli.explain import explain as explain_cli
from archon_search.embedder import ModelEmbedder
from archon_search.services.reindex_service import SOURCE_FOLDER_UNAVAILABLE_DETAIL
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests._model_dependent_embedder import use_model_dependent_embedder
from tests.integration.conftest import ingest_doc
from tests.integration.test_reindex_e2e import _Agent, _app, _Gate
from tests.integration.test_reindex_rebuild import (
    _MODEL_A,
    _MODEL_B,
    _assert_kept,
    _assert_switched,
    _assert_vectors_of,
    _change_model,
    _documents,
    _outcome,
    _rows,
    _without_vectors,
)
from tests.integration.test_reindex_rest_job import _App

pytestmark = pytest.mark.integration

#: Returns every ``(model, text)`` embedded since the last call, and forgets them.
Embedded = Callable[[], list[tuple[str, str]]]


@pytest.fixture
def embedded(monkeypatch: pytest.MonkeyPatch) -> Embedded:
    """Vectors that tell the models apart, and a record of which model embedded which text."""
    use_model_dependent_embedder(monkeypatch)
    calls: list[tuple[str, str]] = []
    encode = ModelEmbedder.encode

    def recording(self: ModelEmbedder, texts: list[str]) -> list[list[float]]:
        calls.extend((self.model_name, text) for text in texts)
        return encode(self, texts)

    monkeypatch.setattr(ModelEmbedder, "encode", recording)

    def take() -> list[tuple[str, str]]:
        taken = calls.copy()
        calls.clear()
        return taken

    return take


def _assert_searches_with(
    model: str, app: _App, agent: _Agent, cli: CliBridge, embedded: Embedded, query: str
) -> None:
    """A single-collection explain on REST, MCP and the CLI names *model* and embeds its query with it alone."""

    def rest() -> dict[str, Any]:
        response = app.client.post("/explain", json={"query": query, "collection": app.name}, headers=app.headers)
        assert response.status_code == 200, response.text
        return response.json()

    def mcp() -> dict[str, Any]:
        return agent.call("explain", query=f"{query} (mcp)", collection=app.name)

    def command_line() -> dict[str, Any]:
        result = cli.invoke(explain_cli, [f"{query} (cli)", "--collection", app.name, "--json"])
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    for explain in (rest, mcp, command_line):
        embedded()
        answer = explain()
        assert answer.get("embedding_model") == model, answer
        assert {used for used, text in embedded() if query in text} == {model}, explain.__name__


def test_e2e_modelChange_allDocumentsRebuilt_searchUsesNewModel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embedded: Embedded
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.02)
    with _app(tmp_path, monkeypatch) as app, cli_against_app(app.client, app.api_key, monkeypatch) as cli:
        agent = _Agent(app, app.api_key)
        app.index("a.md", "b.md")
        ingest_doc(app.client, app.name, "Inline text without a file.", "/nowhere/inline.md", api_key=app.api_key)
        before = _rows(app)
        assert len({row["doc_id"] for row in before}) == 3
        _assert_vectors_of(_MODEL_A, before)

        def assert_rebuilt_with(model: str, query: str) -> None:
            _assert_switched(app, model)
            after = _rows(app)
            _assert_vectors_of(model, after)
            assert _without_vectors(after) == _without_vectors(before)
            _assert_searches_with(model, app, agent, cli, embedded, query)

        # REST
        _change_model(app, _MODEL_B)
        # Until the reindex, the old model answers.
        _assert_searches_with(_MODEL_A, app, agent, cli, embedded, "pending over rest")
        assert _outcome(app.finish(app.reindex())) == ("DONE", _documents(3, 0), None)
        assert_rebuilt_with(_MODEL_B, "switched over rest")

        # MCP
        answer = agent.call("update_collection", collection_name=app.name, embedding_model=_MODEL_A)
        assert answer.get("pending_embedding_model") == _MODEL_A, answer
        assert _outcome(agent.finish(agent.reindex())) == ("DONE", _documents(3, 0), None)
        assert_rebuilt_with(_MODEL_A, "switched over mcp")

        # CLI
        update = cli.invoke(collection_cli, ["update", app.name, "--model", _MODEL_B])
        assert update.exit_code == 0, update.output
        assert app.row().pending_embedding_model == _MODEL_B
        reindex = cli.invoke(collection_cli, ["reindex", app.name, "--wait"])
        assert reindex.exit_code == 0, reindex.output
        assert "3 documents succeeded, 0 failed." in reindex.output
        assert_rebuilt_with(_MODEL_B, "switched over the command line")


def test_e2e_modelChange_cancelBeforeSwitch_oldModelStays_reindexAgain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embedded: Embedded
) -> None:
    gate = _Gate(monkeypatch, "Text about")
    with _app(tmp_path, monkeypatch) as app, cli_against_app(app.client, app.api_key, monkeypatch) as cli:
        agent = _Agent(app, app.api_key)
        app.index("a.md", "b.md")
        _change_model(app)
        before = _rows(app)

        with gate.armed():
            ticket = agent.reindex()
            gate.wait()
            cancelled = agent.call("cancel_job", job_id=ticket["job_id"])
            assert cancelled.get("status") == "CANCELLING", cancelled

        assert _outcome(agent.finish(ticket)) == ("CANCELLED", _documents(0, 0), None)
        _assert_kept(app, before)
        _assert_vectors_of(_MODEL_A, _rows(app))
        _assert_searches_with(_MODEL_A, app, agent, cli, embedded, "after the cancel")

        # Writes work again, still with the old model; the next reindex rebuilds the new document too.
        app.index("c.md")
        written = _rows(app)
        assert {Path(row["source_path"]).name for row in written} == {"a.md", "b.md", "c.md"}
        _assert_vectors_of(_MODEL_A, written)
        assert _outcome(app.finish(app.reindex())) == ("DONE", _documents(3, 0), None)
        _assert_switched(app, _MODEL_B)
        after = _rows(app)
        _assert_vectors_of(_MODEL_B, after)
        assert _without_vectors(after) == _without_vectors(written)
        _assert_searches_with(_MODEL_B, app, agent, cli, embedded, "after the second reindex")


def test_e2e_modelChange_missingFolder_failedOldModelStays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embedded: Embedded
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.02)
    failed = ("FAILED", _documents(0, 0), SOURCE_FOLDER_UNAVAILABLE_DETAIL)
    with _app(tmp_path, monkeypatch) as app, cli_against_app(app.client, app.api_key, monkeypatch) as cli:
        agent = _Agent(app, app.api_key)
        app.index("a.md", "b.md")
        _change_model(app)
        before = _rows(app)
        _assert_vectors_of(_MODEL_A, before)

        gone = app.folder.rename(tmp_path / "gone")

        assert _outcome(app.finish(app.reindex())) == failed
        _assert_kept(app, before)
        assert _outcome(agent.finish(agent.reindex())) == failed
        _assert_kept(app, before)
        result = cli.invoke(collection_cli, ["reindex", app.name, "--wait"])
        assert result.exit_code == 1, result.output
        assert SOURCE_FOLDER_UNAVAILABLE_DETAIL in result.output
        assert "0 documents succeeded, 0 failed." in result.output
        _assert_kept(app, before)
        _assert_searches_with(_MODEL_A, app, agent, cli, embedded, "with the folder missing")

        # The change is still pending: once the folder is back, a reindex applies it.
        gone.rename(app.folder)
        assert _outcome(app.finish(app.reindex())) == ("DONE", _documents(2, 0), None)
        _assert_switched(app, _MODEL_B)
        _assert_vectors_of(_MODEL_B, _rows(app))
