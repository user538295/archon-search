"""End to end: the collection list and the collection detail of a real app answer the same values."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from archon_search.progress import CollectionProgress, IndexingStatus
from tests.integration.conftest import ingest_doc, make_real_app, wait_for_job_done
from tests.integration.test_collections_rest_list import (
    _ENTRY_FIELDS,
    _OTHER_KEY,
    _auth,
    _by_name,
    _folder,
    _store_row,
)

pytestmark = pytest.mark.integration


def test_e2e_detailEqualsListEntryForEveryCollection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced, added, plain, left = (_folder(tmp_path, name) for name in ("synced", "added", "plain", "left"))
    with make_real_app(
        tmp_path,
        monkeypatch,
        namespaces={_OTHER_KEY: "team"},
        toml_content=f'[collections]\ncollections = ["{synced}"]\n',
    ) as (client, config, key):
        store = client.app.state.search_store
        state_store = client.app.state.state_store
        posted = client.post("/collections/", json={"path": added}, headers=_auth(key))
        assert posted.status_code == 202, posted.text
        wait_for_job_done(client, posted.json()["job_id"], what="the first ingest of the added collection")
        ingest_doc(client, "direct", "Some text about retrieval.", "/virtual/direct.txt", api_key=key)
        ingest_doc(client, "left", "Some text about retrieval.", "/virtual/left.txt", api_key=key)
        client.portal.call(store.delete_collection_meta, "left", "default")
        assert client.portal.call(store.get_acl_stats, "left")[1] >= 1
        _store_row(client, "described", last_described=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
        _store_row(client, "teamdocs", namespace="team")
        state_store.update_collection("described", CollectionProgress(status=IndexingStatus.FAILED))
        config.collections = [synced, added, plain, left]
        # The startup sync recorded its own completion time, which is not the row's ``last_indexed``.
        progress = state_store.read().collections["synced"]
        row = client.portal.call(store.get_collection_meta, "synced")
        assert progress.status == IndexingStatus.DONE
        assert datetime.fromisoformat(progress.completed_at) != row.last_indexed

        listed: dict[str, dict[str, Any]] = {}
        for api_key, names in (
            (key, {"added", "described", "direct", "left", "plain", "synced"}),
            (_OTHER_KEY, {"teamdocs"}),
        ):
            entries = _by_name(client, api_key)
            # The loop only proves something if every kind of entry was really listed.
            assert set(entries) == names
            for name, entry in entries.items():
                response = client.get(f"/collections/{name}", headers=_auth(api_key))
                assert response.status_code == 200, f"{name}: {response.text}"
                detail = response.json()
                assert {field: detail[field] for field in _ENTRY_FIELDS} == entry, name
                if not entry["searchable"]:
                    assert (detail["acl_protected_count"], detail["acl_open_count"]) == (0, 0), name
                listed[name] = entry

        assert (listed["synced"]["path"], listed["synced"]["status"]) == (synced, "done")
        assert listed["synced"]["last_indexed"] is not None
        assert (listed["added"]["path"], listed["added"]["searchable"]) == (added, True)
        assert listed["direct"]["last_indexed"] is not None
        assert (listed["direct"]["doc_count"], listed["direct"]["path"]) == (1, "")
        assert (listed["described"]["status"], listed["described"]["last_described"] is not None) == ("failed", True)
        assert listed["teamdocs"]["namespace"] == "team"
        for name, path in (("left", left), ("plain", plain)):
            entry = listed[name]
            assert (entry["path"], entry["searchable"], entry["doc_count"], entry["chunk_count"]) == (path, False, 0, 0)
