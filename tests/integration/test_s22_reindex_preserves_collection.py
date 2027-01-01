"""S22: reindex must not remove the collection.

Third assertion of the S22 reindex scenario (see backlog
``202607280906-S22-collection_still_in_list``): after
``archon-search collection reindex <name> --wait`` the collection MUST still
appear in ``archon-search collection list``. Reindex re-embeds the corpus; it
must never drop the collection's table or ``CollectionMeta`` row.

Pins the invariant end-to-end: real app + a configured folder, drive the
reindex job to a terminal state, then assert the collection is STILL listed.
"""
from __future__ import annotations

import time

import pytest

from archon_search.sync import path_to_collection_name
from tests.integration.conftest import ingest_file_via_path, make_real_app


def _collection_names(client, api_key: str) -> list[str]:
    resp = client.get("/collections/", headers={"Authorization": f"Bearer {api_key}"})
    assert resp.status_code == 200, resp.text
    return [c["name"] for c in resp.json()]


@pytest.mark.integration
def test_reindex_does_not_remove_collection(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "single-docs"
    folder.mkdir()
    doc = folder / "single.md"
    doc.write_text("# Single\nThis is a standalone document about semantic search.\n")

    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        cfg.collections.append(str(folder))
        name = path_to_collection_name(str(folder))
        headers = {"Authorization": f"Bearer {api_key}"}
        ingest_file_via_path(client, name, str(doc), api_key=api_key)

        # Guard against vacuity: the collection is listed BEFORE reindex.
        assert name in _collection_names(client, api_key)

        resp = client.post(f"/collections/{name}/reindex", headers=headers)
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["job_id"]

        # Drive the reindex job to a terminal state (TestClient background tasks run).
        deadline = time.monotonic() + 10.0
        status = None
        while time.monotonic() < deadline:
            r = client.get(f"/jobs/{job_id}", headers=headers)
            assert r.status_code == 200
            status = r.json()["status"]
            if status in {"DONE", "FAILED", "CANCELLED"}:
                break
            time.sleep(0.05)
        assert status == "DONE", f"reindex did not complete: {status}"

        # The invariant: reindex did NOT remove the collection — still listed.
        assert name in _collection_names(client, api_key)
