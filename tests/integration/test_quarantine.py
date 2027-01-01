"""A collection whose model switch cannot be put back is quarantined (S17 BE-15, S37): real store, app and MCP."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from lancedb.table import AsyncTags

from archon_search.collection_meta import CollectionMeta
from archon_search.model_switch_store import SWITCH_TAG_PREFIX, Promotion
from archon_search.services.authz import AuthIdentity
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import ExplainService
from archon_search.store import QUARANTINED_DETAIL, SearchStore, StoreQuarantinedError
from archon_search.types import MigrationKind, MigrationSpec
from tests.integration.conftest import ingest_doc
from tests.integration.test_model_switch_store import _COL as _STORE_COL
from tests.integration.test_model_switch_store import (
    _JOB,
    _promotion,
    _refuse_delete,
    _seed,
    _tags,
    _vectors,
)
from tests.integration.test_read_consistent_across_switch import (
    _OLD_MODEL,
    _cache,
    _chunks,
    _config,
    _pipeline,
)
from tests.integration.test_reindex_e2e import _Agent, _app
from tests.integration.test_reindex_rest_job import _App

pytestmark = pytest.mark.integration


async def _break(patched: pytest.MonkeyPatch, store: SearchStore, name: str, job_id: str) -> None:
    """Run a switch of *name* whose row write fails and whose restore point cannot be dropped: it stays unsettled."""
    chunk_ids = [chunk.chunk_id async for batch in store.model_switch.read_chunk_texts(name, "default") for chunk in batch]
    dimension = await store.get_stored_vector_dimension(name)
    vectors = np.ones((len(chunk_ids), dimension), dtype=np.float32)

    async def fail(*_args: object) -> None:
        raise OSError("disk full")

    patched.setattr(store.model_switch, "_write_promoted_row", fail)
    patched.setattr(AsyncTags, "delete", _refuse_delete)
    with pytest.raises(OSError, match="tag store down"):
        await store.model_switch.switch_model(
            name, chunk_ids, vectors, Promotion(job_id, "other-model", None, None)
        )


async def _seed_for_search(store: SearchStore, name: str, namespace: str = "default") -> None:
    await store.ensure_collection(name, len(_chunks(name)[0].vector))
    await store.ingest_chunks(name, _chunks(name), namespace=namespace)
    await store.rebuild_fts_index(name)
    await store.update_collection_meta(
        CollectionMeta(name=name, namespace=namespace, active_embedding_model=_OLD_MODEL, reindex_job_id=_JOB)
    )


@contextmanager
def _quarantined(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kwargs: object) -> Iterator[tuple[_App, str]]:
    """The app with one quarantined collection (``app.name``) and one healthy one (the returned name)."""
    with _app(tmp_path, monkeypatch, **kwargs) as app:
        app.index("a.md")
        store = app.client.app.state.search_store
        healthy = "healthy"
        ingest_doc(app.client, healthy, "healthy words", "/nowhere/h.md", api_key=app.api_key)

        async def break_it() -> None:
            async with store.locked_collection_meta(app.name) as meta:
                meta.reindex_job_id = _JOB
                await store.update_collection_meta(meta, _locked_by_caller=True)
            with monkeypatch.context() as patched:
                await _break(patched, store, app.name, _JOB)

        app.client.portal.call(break_it)
        yield app, healthy


def _assert_busy(response: object) -> None:
    assert response.status_code == 503, response.text
    assert "store_busy" in response.text and QUARANTINED_DETAIL in response.text, response.text


def _doc_id(app: _App, name: str) -> str:
    response = app.client.get(f"/collections/{name}/documents", headers=app.headers)
    assert response.status_code == 200, response.text
    return response.json()["items"][0]["doc_id"]


def test_restoreFails_readsAndWritesStoreBusy_othersServed_deleteAndAddAgain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with _quarantined(tmp_path, monkeypatch) as (app, healthy):
        assert any(app.name in r.getMessage() and "quarantined" in r.getMessage() for r in caplog.records)

        def post(path: str, **body: object) -> object:
            return app.client.post(path, json=body, headers=app.headers)

        _assert_busy(post("/search", query="words", collection=app.name))
        assert post("/search", query="words", collection=healthy).json()["results"]
        routed = post("/explain", query="words")
        assert routed.status_code == 200, routed.text
        assert routed.json()["collection"] == healthy
        route = post("/route", query="words")
        assert route.status_code == 200, route.text
        assert app.name not in route.text

        assert app.client.delete(f"/collections/{app.name}", headers=app.headers).status_code == 200
        app.index("a.md")
        assert post("/search", query="words", collection=app.name).status_code == 200


def test_quarantined_everySurface_answersStoreBusy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _quarantined(tmp_path, monkeypatch, toml="[openai_shim]\nenabled = true\n") as (app, healthy):
        client, headers, name = app.client, app.headers, app.name

        def post(path: str, **body: object) -> object:
            return client.post(path, json=body, headers=headers)

        for path in ("/search", "/explain"):
            _assert_busy(post(path, query="words", collection=name))
            _assert_busy(post(path, query="words", collections=[healthy, name]))
        _assert_busy(post("/search-with-context", query="words", collection=name, context_window=1))
        _assert_busy(client.get(f"/collections/{name}/documents", headers=headers))
        _assert_busy(client.get(f"/collections/{name}/expiring", headers=headers))
        _assert_busy(client.delete(f"/collections/{name}/documents/{'a' * 64}", headers=headers))
        _assert_busy(post(f"/collections/{name}/export"))
        _assert_busy(client.patch(f"/collections/{name}", json={"default_ttl_seconds": 60}, headers=headers))
        _assert_busy(client.put(f"/collections/{name}/description", json={"description": "x"}, headers=headers))
        _assert_busy(client.delete(f"/collections/{name}/description", headers=headers))
        # A new reindex must not overwrite the job pointer the restore needs.
        _assert_busy(post(f"/collections/{name}/reindex"))
        _assert_busy(post(f"/collections/{name}/reindex-metadata"))
        assert app.row().reindex_job_id == _JOB
        # Refused before a job exists: no retry would end a job the store refuses.
        jobs = len(app.jobs.list())
        _assert_busy(post(f"/collections/{name}/reindex-metadata", dry_run=True))
        _assert_busy(client.post(f"/collections/{name}/describe", headers=headers))

        async def rewrite_pending(*_args: object) -> list[MigrationSpec]:
            return [MigrationSpec(name="rewrite", kind=MigrationKind.REWRITE, description="", introduced_at=0)]

        monkeypatch.setattr(app.store, "pending_migrations", rewrite_pending)
        _assert_busy(post(f"/collections/{name}/migrate", backup_confirmed=True))
        assert len(app.jobs.list()) == jobs

        chat = {"messages": [{"role": "user", "content": "words"}]}
        _assert_busy(post("/v1/chat/completions", model=f"archon-search/{name}", **chat))
        assert post("/v1/chat/completions", model="archon-search", **chat).status_code == 200

        agent = _Agent(app, app.api_key)
        calls = {
            "search": {"query": "words", "collection": name},
            "search_with_context": {"query": "words", "collection": name},
            "explain": {"query": "words", "collection": name},
            "list_documents": {"collection": name},
            "list_expiring_documents": {"collection": name},
            "delete_document": {"collection": name, "doc_id": "a" * 64},
            "export_collection": {"collection": name},
            "reindex_collection": {"collection": name},
            "reindex_metadata": {"collection": name},
            "update_collection": {"collection_name": name, "default_ttl_seconds": 60},
            "set_collection_description": {"collection_name": name, "description": "x"},
        }
        for tool, arguments in [*calls.items(), ("reindex_metadata", {"collection": name, "dry_run": True})]:
            answer = agent.call(tool, **arguments)
            assert (answer.get("code"), answer.get("error")) == ("store_busy", QUARANTINED_DETAIL), (tool, answer)


def test_quarantined_listAndSyncStillWork_ingestAndMigrateRefused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _quarantined(tmp_path, monkeypatch) as (app, healthy):
        client, headers = app.client, app.headers
        store = client.app.state.search_store

        listed = client.get("/collections/", headers=headers)
        assert listed.status_code == 200, listed.text
        assert {app.name, healthy} <= {entry["name"] for entry in listed.json()}
        assert client.get(f"/collections/{app.name}", headers=headers).status_code == 200

        sync = client.post("/sync", headers=headers)
        assert app.finish(sync)["status"] == "DONE"

        async def writes() -> None:
            async def refused(awaitable: object) -> None:
                with pytest.raises(StoreQuarantinedError):
                    await awaitable

            spec = MigrationSpec(name="migrate_acl", kind=MigrationKind.IN_PLACE, description="", introduced_at=0)
            await refused(store.apply_in_place_migrations(healthy, "default", [spec]))
            await refused(store.touch_last_indexed(app.name, None))
            await refused(store.delete_document(app.name, "a" * 64))
            await refused(store.reindex_metadata(app.name, dry_run=True))

        client.portal.call(writes)
        ingest = client.post(
            "/ingest",
            json={"collection": app.name, "documents": [{"text": "new", "source_path": "/nowhere/n.md"}]},
            headers=headers,
        )
        _assert_busy(ingest)


@pytest.mark.filterwarnings(r"ignore:optimize\(cleanup_older_than=0\) removes every version:UserWarning")
async def test_prune_dropsOnlyLeftoverSwitchTags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SearchStore(tmp_path / "db")
    await store.connect()
    try:
        await _seed(store)
        table = await store._require_connected().open_table(_STORE_COL)
        leftover = SWITCH_TAG_PREFIX + "finished-job"
        await table.tags.create(leftover, await table.version())
        async with store.lock_for(_STORE_COL):
            store.model_switch.mark_rebuilding(_STORE_COL)
        await store.prune_versions(timedelta(0))
        assert await _tags(store) == [leftover]
        store.model_switch.clear_rebuilding(_STORE_COL)

        await store.prune_versions(timedelta(0))
        assert await _tags(store) == []

        with monkeypatch.context() as patched:

            async def fail(*_args: object) -> None:
                raise OSError("disk full")

            patched.setattr(store.model_switch, "_write_promoted_row", fail)
            patched.setattr(AsyncTags, "delete", _refuse_delete)
            with pytest.raises(OSError, match="tag store down"):
                await store.model_switch.switch_model(_STORE_COL, *_vectors("a-0", "b-0"), _promotion())
        await store.prune_versions(timedelta(0))
        assert await _tags(store) == [SWITCH_TAG_PREFIX + _JOB]

        # A settle that succeeds lifts the quarantine.
        assert await store.model_switch.settle(_STORE_COL) is False
        assert not store.model_switch.is_quarantined(_STORE_COL)
    finally:
        await store.disconnect()


async def test_explainFanout_anotherNamespacesQuarantinedName_excludedNotFound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SearchStore(tmp_path / "db")
    await store.connect()
    try:
        await _seed_for_search(store, "broken")
        await _seed_for_search(store, "mine", namespace="tenant")
        with monkeypatch.context() as patched:
            await _break(patched, store, "broken", _JOB)
        service = ExplainService(_pipeline(store), _config(), embedder_cache=_cache())

        outcome = await service.explain(
            ExplainCommand(query="alpha", collections=("mine", "broken")), AuthIdentity("tenant", admin=False)
        )

        assert [(e.name, e.reason) for e in outcome.excluded_collections] == [("broken", "not_found")]
        assert outcome.results
    finally:
        await store.disconnect()
