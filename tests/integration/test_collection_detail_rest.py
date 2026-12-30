"""REST ``GET``, ``PATCH``, ``PUT`` and ``DELETE`` description answers of one collection, on a real app."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from archon_search.collection_meta import DescriptionStatus, DescriptionStoredStatus
from tests.integration.conftest import _await_startup_sync, ingest_doc, make_real_app
from tests.integration.test_collections_rest_list import _auth, _folder, _store_row

pytestmark = pytest.mark.integration

_OTHER_KEY = "f" * 64


class _Pending:
    """A lifecycle with a generation in flight for every collection."""

    def overlay_status(self, collection: str, stored: DescriptionStoredStatus | None) -> DescriptionStatus | None:
        return "pending"


def _unstored(name: str, path: str, model: str) -> dict[str, Any]:
    return {
        "name": name,
        "path": path,
        "namespace": "default",
        "description": "",
        "description_source": None,
        "description_status": None,
        "doc_count": 0,
        "chunk_count": 0,
        "status": "not_yet_indexed",
        "searchable": False,
        "active_embedding_model": model,
        "pending_embedding_model": None,
        "needs_reindex": False,
        "last_indexed": None,
        "last_described": None,
        "reindex_job_id": None,
        "centroid_present": False,
        "acl_protected_count": 0,
        "acl_open_count": 0,
        "default_ttl_seconds": None,
        "schema_version": 0,
    }


def test_restDetail_answersUnchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = _folder(tmp_path, "cfg")
    long_name = "n" * 65
    invalid = _folder(tmp_path, long_name)
    with make_real_app(tmp_path, monkeypatch, namespaces={_OTHER_KEY: "team"}) as (client, config, key):
        _await_startup_sync(client.app)
        ingest_doc(client, "stored", "Some text about retrieval.", "/virtual/stored.txt", api_key=key)
        _store_row(
            client,
            "row",
            description="By hand.",
            description_source="manual",
            description_status="ok",
            last_described=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
            default_ttl_seconds=60,
        )
        config.collections = [configured, invalid]

        def get(name: str, api_key: str = key) -> tuple[int, Any]:
            response = client.get(f"/collections/{name}", headers=_auth(api_key))
            return response.status_code, response.json()

        status, stored = get("stored")
        assert status == 200
        assert stored.keys() == _unstored("", "", "").keys()
        assert (stored["namespace"], stored["path"], stored["searchable"]) == ("default", "", True)
        assert (stored["doc_count"], stored["status"], stored["centroid_present"]) == (1, "indexed", True)
        assert stored["chunk_count"] >= 1
        assert stored["acl_protected_count"] + stored["acl_open_count"] == stored["chunk_count"]

        status, row = get("row")
        assert status == 200
        assert row == _unstored("row", "", config.embedding_model) | {
            "description": "By hand.",
            "description_source": "manual",
            "description_status": "ok",
            "searchable": True,
            "last_described": "2026-01-02T03:04:05+00:00",
            "default_ttl_seconds": 60,
            "schema_version": row["schema_version"],
        }

        assert get("cfg") == (200, _unstored("cfg", configured, config.embedding_model))
        assert get(long_name) == (200, _unstored(long_name, invalid, config.embedding_model))
        for name, api_key in (("stored", _OTHER_KEY), ("cfg", _OTHER_KEY), ("unknown", key)):
            assert get(name, api_key) == (404, {"detail": f"Collection '{name}' not found"})


@pytest.mark.parametrize("failing", ["get_collection_meta", "get_all_collections_meta"])
def test_restDetail_metadataFailure_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    configured = _folder(tmp_path, "cfg")
    with make_real_app(tmp_path, monkeypatch, raise_server_exceptions=False) as (client, config, key):
        _await_startup_sync(client.app)
        config.collections = [configured]
        monkeypatch.setattr(client.app.state.search_store, failing, AsyncMock(side_effect=OSError("/secret/path")))

        response = client.get("/collections/cfg", headers=_auth(key))

        assert response.status_code == 503
        assert response.json()["code"] == "metadata_store_error"
        assert "/secret/path" not in response.text


def test_patchAndDescription_equalFollowingGet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        _await_startup_sync(client.app)
        ingest_doc(client, "docs", "Some text about retrieval.", "/virtual/docs.txt", api_key=key)
        config.collections = [folder]
        with monkeypatch.context() as patch:
            patch.setattr(client.app.state, "description_lifecycle", _Pending())
            url = "/collections/docs"

            def answer(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
                response = client.request(method, path, headers=_auth(key), **kwargs)
                assert response.status_code == 200, response.text
                return response.json()

            patched = answer("PATCH", url, json={"default_ttl_seconds": 60})
            assert patched == answer("GET", url)
            assert (patched["description_status"], patched["path"], patched["doc_count"]) == ("pending", folder, 1)

            described = answer("PUT", f"{url}/description", json={"description": "By hand."})
            assert described == answer("GET", url)
            assert (described["description_status"], described["path"]) == ("ok", folder)

            cleared = answer("DELETE", f"{url}/description")
            assert cleared["description_status"] is None
            assert answer("GET", url) == cleared | {"description_status": "pending"}
