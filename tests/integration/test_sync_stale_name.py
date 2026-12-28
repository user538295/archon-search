"""A sync or watcher that holds a name from before a ``DELETE`` writes nothing under it and undoes nothing."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.server.app import _sync_watched_collection
from tests.integration._collection_helpers import (
    add_done,
    collections_toml,
    list_entries,
    make_folder,
    persisting,
)
from tests.integration.conftest import make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

_STEP_TIMEOUT_S = 30.0


class _HeldSync:
    """A ``POST /sync`` held at its first file ingest until :meth:`finish`; later ingests pass through."""

    def __init__(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        reached, self._release = threading.Event(), threading.Event()
        pipeline = client.app.state.pipeline
        real_ingest_file = pipeline.ingest_file

        async def held_ingest_file(*args: Any, **kwargs: Any) -> Any:
            if not reached.is_set():
                reached.set()
                assert await asyncio.to_thread(self._release.wait, _STEP_TIMEOUT_S), "the sync was never released"
            return await real_ingest_file(*args, **kwargs)

        monkeypatch.setattr(pipeline, "ingest_file", held_ingest_file)
        response = client.post("/sync")
        assert response.status_code == 202, response.text
        self._client, self._job_id = client, response.json()["job_id"]
        assert reached.wait(_STEP_TIMEOUT_S), "the sync ingested nothing: test setup"

    def finish(self) -> None:
        self._release.set()
        wait_for_job_done(self._client, self._job_id, what="sync")


def _add_file(folder: str) -> None:
    (Path(folder) / "new.txt").write_text("text added after the first sync.\n")


def _delete(client: TestClient, name: str) -> None:
    response = client.delete(f"/collections/{name}")
    assert response.status_code == 200, response.text


def _readd_under_another_name(client: TestClient, first: str, second: str) -> None:
    """Delete ``docs`` (folder *first*), give its name to folder *second* and add *first* back."""
    _delete(client, "docs")
    assert add_done(client, second) == "docs"
    assert add_done(client, first) == "a_docs"


def _doc_count(client: TestClient, name: str) -> int:
    return list_entries(client)[name]["doc_count"]


def test_sync_staleName_writesNothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    alpha = make_folder(tmp_path, "alpha")
    first = make_folder(tmp_path, "a/docs")
    second = make_folder(tmp_path, "b/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([alpha, first])) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        _add_file(alpha)
        _add_file(first)
        sync = _HeldSync(client, monkeypatch)  # holds "alpha"; "docs" is still to come
        _readd_under_another_name(client, first, second)
        assert _doc_count(client, "docs") == 1

        sync.finish()

        assert _doc_count(client, "alpha") == 2  # the sync did run to its end
        assert _doc_count(client, "docs") == 1, "the sync wrote a/docs into the collection b/docs now has"


def test_watcher_staleName_writesNothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = make_folder(tmp_path, "a/docs")
    second = make_folder(tmp_path, "b/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([first])) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        _readd_under_another_name(client, first, second)
        _add_file(first)

        client.portal.call(_sync_watched_collection, client.app, "docs", first)

        assert _doc_count(client, "docs") == 1, "the watcher wrote a/docs into the collection b/docs now has"
        client.portal.call(_sync_watched_collection, client.app, "a_docs", first)
        assert _doc_count(client, "a_docs") == 2


def test_sync_deleteMidRun_manifestEntryStaysRemoved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    alpha = make_folder(tmp_path, "alpha")
    beta = make_folder(tmp_path, "beta")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([alpha, beta])) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        _add_file(alpha)
        sync = _HeldSync(client, monkeypatch)  # holds "alpha"; "beta" has no change
        _delete(client, "beta")

        sync.finish()

        manifest = json.loads((tmp_path / "db" / "sync_manifest.json").read_text())
        assert manifest == {"alpha": alpha}
