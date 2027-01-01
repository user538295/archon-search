"""A server process killed in the middle of a model switch, seen from the next start over the same data (S17 T-8).

The child is a real process ended by ``os._exit``: no ``except``, ``finally`` or shutdown step of the switch runs.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import pickle
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import lancedb
import pytest
from fastapi.testclient import TestClient

from archon_search.llm_client import token_counter
from archon_search.reranker import ModelReranker
from archon_search.server import app as server_app
from archon_search.sync import path_to_collection_name
from tests import _model_host_guard
from tests._model_dependent_embedder import use_model_dependent_embedder
from tests._token_counter_stub import StubTokenizer
from tests.integration.conftest import _assemble_real_app, _await_startup_sync
from tests.integration.test_reindex_rebuild import (
    _MODEL_A,
    _MODEL_B,
    _assert_switched,
    _assert_vectors_of,
    _outcome,
)
from tests.integration.test_reindex_rest_job import _App
from tests.integration.test_reindex_rest_job import _app as _first_start
from tests.integration.test_reindex_startup import (
    _assert_old_model_pending,
    _job,
    _seed_synced_folder,
    _tags,
)

pytestmark = pytest.mark.integration

_EXIT_CODE = 137
_LEFT_BEHIND = "left-behind.pickle"

#: The chunker stub is installed before anything imports ``archon_search``, as ``tests/conftest.py`` does.
_CHILD = """
import sys
from pathlib import Path
from tests._search_stubs import install_stubs
install_stubs()
from tests.integration.test_reindex_crash_e2e import _die_mid_switch
_die_mid_switch(Path(sys.argv[1]))
"""


def _stub_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """What ``tests/conftest.py`` stubs for a test, for a process that has no pytest session."""

    def predict(self: ModelReranker, pairs: list[tuple[str, str]]) -> list[float]:
        self._cross_encoder = object()  # type: ignore[assignment]  # warm, as the real first call leaves it
        return [0.5] * len(pairs)

    use_model_dependent_embedder(monkeypatch)
    monkeypatch.setattr(ModelReranker, "predict", predict)
    monkeypatch.setattr(token_counter, "load_gpt2_tokenizer", StubTokenizer)


def _die_mid_switch(tmp_path: Path) -> None:
    """The child: index a folder, ask for another model and exit between the vector commit and the row write."""
    monkeypatch = pytest.MonkeyPatch()
    _stub_models(monkeypatch)
    with contextlib.ExitStack() as guards:
        _model_host_guard.install_guards(guards)
        with _first_start(tmp_path, monkeypatch) as app:
            (app.folder / "zebra.md").write_text("Zebras graze on the savanna.\n", encoding="utf-8")
            _seed_synced_folder(app)
            switch = app.store.model_switch
            before: list[dict[str, Any]] = []

            async def die(_db: Any, _row: Any, promotion: Any) -> None:
                (tmp_path / _LEFT_BEHIND).write_bytes(pickle.dumps((promotion.job_id, app.name, before)))
                os._exit(_EXIT_CODE)

            async def read_rows() -> None:
                before.extend([row async for row in app.store.list_chunks_raw(app.name, "default")])

            app.client.portal.call(read_rows)
            before.sort(key=lambda row: row["chunk_id"])
            monkeypatch.setattr(switch, "_write_promoted_row", die)
            response = app.reindex()
            assert response.status_code == 202, response.text
            time.sleep(60)
            raise AssertionError(f"the switch never reached the row write: {_job(app, response.json()['job_id'])}")


def test_e2e_killedMidSwitch_startRestoresOldVectors_searchWorks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_model_dependent_embedder(monkeypatch)
    child = subprocess.run(
        [sys.executable, "-c", _CHILD, str(tmp_path)],
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert child.returncode == _EXIT_CODE, child.stderr
    job_id, name, before = pickle.loads((tmp_path / _LEFT_BEHIND).read_bytes())
    _assert_vectors_of(_MODEL_A, before)
    # The kill left the new vectors on disk, so what the next start serves is what it restored.
    table = lancedb.connect(tmp_path / "db").open_table(name)
    _assert_vectors_of(_MODEL_B, table.to_arrow().to_pylist())

    # The startup sync runs after the server has begun to serve: held, it cannot be what puts the old vectors back.
    release = threading.Event()
    startup_sync = server_app._run_startup_sync

    async def held_sync(*args: Any) -> None:
        await asyncio.to_thread(release.wait, 30)
        await startup_sync(*args)

    monkeypatch.setattr(server_app, "_run_startup_sync", held_sync)
    folder = tmp_path / "docs"
    server, config, api_key = _assemble_real_app(tmp_path, monkeypatch)
    config.collections.append(str(folder))
    with TestClient(server) as client:
        headers = {"Authorization": f"Bearer {api_key}"}
        app = _App(client, config, headers, api_key, folder, path_to_collection_name(str(folder)))
        assert app.name == name
        try:
            _assert_old_model_pending(app, before)

            # The query is a stored text: its vector under the old model is at distance 0 from that chunk alone.
            zebra = next(row for row in before if "Zebras" in row["text"])
            response = app.client.post(
                "/explain", json={"query": zebra["text"], "collection": name}, headers=app.headers
            )
            assert response.status_code == 200, response.text
            answer = response.json()
            assert answer["embedding_model"] == _MODEL_A
            found = {result["chunk_id"]: result["breakdown"] for result in answer["results"]}[zebra["chunk_id"]]
            assert (found["vector_rank"], found["vector_score"]) == (0, 0.0), found
            assert found["fts_rank"] == 0, found
            assert not server.state._startup_sync_task.done()
        finally:
            release.set()
        _await_startup_sync(server)

        assert _outcome(_job(app, job_id)) == ("FAILED", None, "process_restart")
        _assert_old_model_pending(app, before)  # the startup sync read nothing again
        assert _tags(app) == []
        assert app.client.app.state.state_store.read().collections[name].indexed_embedding_model == _MODEL_A

        response = app.client.post("/search", json={"query": "savanna", "collection": name}, headers=app.headers)
        assert response.status_code == 200, response.text
        assert zebra["chunk_id"] in [result["chunk_id"] for result in response.json()["results"]]

        # The row's pointer to the failed job holds nothing back: the next reindex applies the pending change.
        assert app.finish(app.reindex())["status"] == "DONE"
        _assert_switched(app, _MODEL_B)
