"""S22: a collection created by a single-file ingest is known to reindex, and a reindex of it changes nothing.

Reproduces the backlog bug ``202607280906-S22-reindex_exits_zero``:
ingesting one file into a fresh collection via ``POST /ingest`` writes the
LanceDB table and a meta row, but ``POST /collections/{name}/reindex`` returned
404 — because the handler gated on config-declared collection paths, which a
single-file ingest never adds. Same class of bug as S09 and S12.

Such a collection has no source folder to read again, so the reindex is refused
with that reason (not "not found", and not a job that did nothing).
"""
from __future__ import annotations

import pytest

from tests.integration.conftest import ingest_file_via_path, make_real_app


@pytest.mark.integration
def test_single_file_ingest_collection_reindex_refused_nothing_changed(tmp_path, monkeypatch) -> None:
    doc = tmp_path / "single.md"
    doc.write_text("# Single\nThis is a standalone document about semantic search.\n")

    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        ingest_file_via_path(client, "single-docs", str(doc), api_key=api_key)
        before = client.get("/collections/single-docs", headers=headers).json()["chunk_count"]

        resp = client.post("/collections/single-docs/reindex", headers=headers)

        assert (resp.status_code, resp.json()) == (
            422,
            {"detail": "nothing to reindex: the collection has no source folder and no pending model change"},
        )
        assert client.get("/collections/single-docs", headers=headers).json()["chunk_count"] == before
        # A truly-absent collection still 404s.
        resp = client.post("/collections/does-not-exist/reindex", headers=headers)
        assert resp.status_code == 404, resp.text
