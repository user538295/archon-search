"""``DELETE /collections/{name}`` over the collection registry service: bodies, the admin rule and the refusals."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.collection_meta import CollectionMeta
from archon_search.config import load_config
from archon_search.constants import INGEST_LOCK_TIMEOUT_S
from archon_search.types import IngestJob, JobStatus
from tests.integration._collection_helpers import list_entries, make_folder, persisting
from tests.integration.conftest import ingest_doc, make_real_app

pytestmark = pytest.mark.integration

_PINNED_ONLY_DETAIL = "Collection 'pin' is pinned-only; remove it from 'pinned_collections' in config before deleting."
_WRITER_DETAIL = "an MCP ingest or a collection sync is in progress on this collection; retry after it completes"


def _toml(collections: list[str], pinned: list[str]) -> str:
    return f"[collections]\ncollections = {json.dumps(collections)}\npinned_collections = {json.dumps(pinned)}\n"


def _delete(client: TestClient, name: str, key: str | None = None) -> Any:
    headers = {} if key is None else {"Authorization": f"Bearer {key}"}
    return client.delete(f"/collections/{name}", headers=headers)


def _has_table(client: TestClient, name: str) -> bool:
    store = client.app.state.search_store
    listed = client.portal.call(store._require_connected().list_tables)
    return name in listed.tables


def test_restDelete_fourCollectionKinds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = make_folder(tmp_path, "listed")
    both = make_folder(tmp_path, "both")
    empty = make_folder(tmp_path, "empty", create=False)
    own_file = tmp_path / "own.txt"
    own_file.write_text("own text\n")
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([listed, both, empty], [both])) as (client, _, key):
        config_path = persisting(client, tmp_path, key)
        ingest_doc(client, "own", "own text", str(own_file), api_key=key)
        assert list_entries(client).keys() == {"listed", "both", "empty", "own"}
        assert [_has_table(client, name) for name in ("listed", "both", "empty", "own")] == [True, True, False, True]

        for name in ("listed", "both", "empty", "own"):
            response = _delete(client, name)

            assert response.status_code == 200, response.text
            assert response.json() == {"name": name, "deleted": True}
            assert not _has_table(client, name)
            assert client.get(f"/collections/{name}").status_code == 404
            found = client.post("/search", json={"collection": name, "query": "text"})
            assert (found.status_code, found.json()) == (404, {"detail": "collection not found"}), found.text

        assert list_entries(client) == {}
        config = client.app.state.config
        assert (config.collections, config.pinned_collections) == ([], [])
        on_disk = load_config(config_path)
        assert (on_disk.collections, on_disk.pinned_collections) == ([], [])
        assert [Path(listed, "doc.txt").exists(), Path(both, "doc.txt").exists(), own_file.exists()] == [True] * 3


def test_restDelete_nonAdminListedRefused_ownUnlistedAllowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = make_folder(tmp_path, "listed")
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([listed], [])) as (client, _, key):
        persisting(client, tmp_path, key)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        ingest_doc(client, "own", "own text", str(tmp_path / "own.txt"), api_key=user)

        refused = _delete(client, "listed", user)
        allowed = _delete(client, "own", user)

        assert refused.status_code == 403, refused.text
        assert refused.json() == {"detail": "this operation requires an admin API key"}
        assert client.app.state.config.collections == [listed]
        assert _has_table(client, "listed")
        assert allowed.status_code == 200, allowed.text
        assert allowed.json() == {"name": "own", "deleted": True}
        assert "403" in client.app.openapi()["paths"]["/collections/{name}"]["delete"]["responses"]


def test_restDelete_nonAdminRefused_nothingIndexedAndOwnListedName(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = make_folder(tmp_path, "empty", create=False)
    taken = make_folder(tmp_path, "taken", create=False)
    team_key = "a" * 64
    with make_real_app(
        tmp_path, monkeypatch, toml_content=_toml([empty, taken], []), namespaces={team_key: "team"}
    ) as (client, _, key):
        config_path = persisting(client, tmp_path, key)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        # The team's collection was stored before the folder took the name: a new one would be refused.
        row = CollectionMeta(name="taken", namespace="team", active_embedding_model=client.app.state.config.embedding_model)
        client.portal.call(client.app.state.search_store.update_collection_meta, row)
        ingest_doc(client, "taken", "team text", str(tmp_path / "team.txt"), api_key=team_key)

        for name, caller in (("empty", user), ("taken", team_key)):
            refused = _delete(client, name, caller)

            assert refused.status_code == 403, f"{name}: {refused.text}"
            assert refused.json() == {"detail": "this operation requires an admin API key"}

        assert client.app.state.config.collections == [empty, taken]
        assert load_config(config_path).collections == [empty, taken]
        assert not _has_table(client, "empty")
        assert _has_table(client, "taken")
        own = client.get("/collections/taken", headers={"Authorization": f"Bearer {team_key}"})
        assert (own.status_code, own.json()["doc_count"]) == (200, 1), own.text
        assert "empty" in list_entries(client)


def test_restDelete_busyWhileWriterHolds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        client.headers["Authorization"] = f"Bearer {key}"
        ingest_doc(client, "own", "own text", str(tmp_path / "own.txt"), api_key=key)
        store = client.app.state.search_store

        with client.portal.wrap_async_context_manager(store.collection_writer("own", "default")):
            refused = _delete(client, "own")
        deleted = _delete(client, "own")

        assert refused.status_code == 503, refused.text
        assert refused.json() == {"detail": _WRITER_DETAIL, "code": "store_busy"}
        assert refused.headers["Retry-After"] == str(math.ceil(INGEST_LOCK_TIMEOUT_S))
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"name": "own", "deleted": True}


def test_restDelete_pinnedOnlyAndRunningJob_keptTexts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pinned = make_folder(tmp_path, "pin")
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([], [pinned])) as (client, _, key):
        client.headers["Authorization"] = f"Bearer {key}"
        ingest_doc(client, "own", "own text", str(tmp_path / "own.txt"), api_key=key)
        client.app.state.job_store.create_job(
            IngestJob(
                job_id="running-ingest",
                status=JobStatus.RUNNING,
                created_at="2024-01-01T00:00:00Z",
                updated_at="2999-01-01T00:00:00Z",
                namespace="default",
                collection="own",
            )
        )

        pinned_only = _delete(client, "pin")
        busy = _delete(client, "own")

        assert pinned_only.status_code == 409, pinned_only.text
        assert pinned_only.json() == {"detail": _PINNED_ONLY_DETAIL}
        assert busy.status_code == 503, busy.text
        assert busy.json() == {
            "detail": "job running-ingest is in progress; retry after it completes",
            "code": "store_busy",
        }


def test_restDelete_unreadableMetadata_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = make_folder(tmp_path, "listed")
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([listed], [])) as (client, _, key):
        persisting(client, tmp_path, key)

        async def fail(*args: Any, **kwargs: Any) -> None:
            raise OSError("/secret/store/path is unreadable")

        with monkeypatch.context() as patch:
            patch.setattr(client.app.state.search_store, "get_collection_meta", fail)
            response = _delete(client, "listed")

        assert response.status_code == 503, response.text
        assert response.json() == {
            "detail": "service unavailable: metadata store could not be reached",
            "code": "metadata_store_error",
        }
        assert client.app.state.config.collections == [listed]
        assert _has_table(client, "listed")
        assert "listed" in list_entries(client)
