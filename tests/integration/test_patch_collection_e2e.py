"""End to end (roadmap S13, T-1 to T-3): changing a collection's settings on a real app."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.integration.conftest import make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration


def _sync(client: TestClient, headers: dict[str, str]) -> None:
    """POST /sync and wait until it is done, without a collection error."""
    response = client.post("/sync", headers=headers)
    assert response.status_code == 202, response.text
    job = wait_for_job_done(client, response.json()["job_id"], what="sync")
    assert job.result["errors"] == []


def _record(client: TestClient, name: str) -> Any:
    return client.portal.call(client.app.state.search_store.get_collection_meta, name, "default")


def test_patch_configuredFolder_firstFilesGetExpiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ttl = 3600
    folder = tmp_path / "docs"
    folder.mkdir()
    files = [folder / "first.md", folder / "second.md"]
    for file in files:
        file.write_text(f"# {file.stem}\n\nSome indexed content.\n" * 6)
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        # Configured after the boot: nothing is indexed and no record exists.
        cfg.collections = [str(folder)]
        assert _record(client, "docs") is None

        response = client.patch("/collections/docs", json={"default_ttl_seconds": ttl}, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["default_ttl_seconds"] == ttl
        assert _record(client, "docs").default_ttl_seconds == ttl
        assert client.portal.call(client.app.state.search_store.count_chunks, "docs", "default") == 0

        before = datetime.now(UTC)
        _sync(client, headers)
        after = datetime.now(UTC)

        response = client.get("/collections/docs/expiring", headers=headers)
        assert response.status_code == 200, response.text
        items = response.json()["items"]

    assert sorted(item["source_path"] for item in items) == sorted(str(file.resolve()) for file in files)
    for item in items:
        assert item["expiring_chunk_count"] == item["chunk_count"] > 0
        assert not item["overdue"]
        expires_at = datetime.fromisoformat(item["earliest_expires_at"])
        assert before + timedelta(seconds=ttl) <= expires_at <= after + timedelta(seconds=ttl)
