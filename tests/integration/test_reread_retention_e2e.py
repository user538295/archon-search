"""A re-read keeps tags and expiry date, through REST only (2026-12-31-020, Task 2.1).

Ingest with tags and an expiry, reindex, edit and sync, cleanup, reindex and sync again: a tag-filtered search returns
the file only to its tag, and the file cleanup removed stays removed until it is edited.
"""
from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.sync import path_to_collection_name
from tests.integration.conftest import make_real_app, search, wait_for_job_done

pytestmark = pytest.mark.integration

_DAY_S = 86400
_SHORT_TTL_S = 2
_DEFAULT_TTL_S = 43200  # the collection default, which a re-read must not apply to a file that has a date
_WINDOW_H = 48
_CLEANUP_TIMEOUT_S = 30.0


def _job(client: TestClient, url: str, headers: dict[str, str], body: dict[str, Any] | None = None) -> None:
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 202, f"POST {url}: {response.status_code} {response.text}"
    wait_for_job_done(client, response.json()["job_id"], what=url)


def _edit(path: Path, text: str) -> None:
    mtime = path.stat().st_mtime + 10
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def _listing(client: TestClient, url: str, headers: dict[str, str]) -> dict[str, dict[str, Any]]:
    response = client.get(url, headers=headers)
    assert response.status_code == 200, f"GET {url}: {response.status_code} {response.text}"
    return {Path(item["source_path"]).name: item for item in response.json()["items"]}


def _tags(client: TestClient, col: str, headers: dict[str, str]) -> dict[str, list[str]]:
    return {name: item["scopes"] for name, item in _listing(client, f"/collections/{col}/documents", headers).items()}


def _dates(client: TestClient, col: str, headers: dict[str, str]) -> dict[str, str]:
    url = f"/collections/{col}/expiring?within_hours={_WINDOW_H}"
    return {name: item["earliest_expires_at"] for name, item in _listing(client, url, headers).items()}


def _found(client: TestClient, col: str, query: str, tag: str, headers: dict[str, str]) -> set[str]:
    response = client.post("/search", json={"collection": col, "query": query, "scope_filter": tag}, headers=headers)
    assert response.status_code == 200, f"search: {response.status_code} {response.text}"
    return {Path(item["source_path"]).name for item in response.json()["results"]}


def _run_cleanup(client: TestClient, col: str, headers: dict[str, str], gone: str) -> None:
    """Trigger maintenance and wait until *gone* is no longer a document of *col*."""
    response = client.post("/maintenance/trigger", headers=headers)
    assert response.status_code == 202, f"trigger: {response.status_code} {response.text}"
    deadline = time.monotonic() + _CLEANUP_TIMEOUT_S
    while gone in _tags(client, col, headers):
        assert time.monotonic() < deadline, f"cleanup did not remove {gone}"
        time.sleep(0.1)


def test_e2e_reread_tagFilteredSearchUnchanged_removedFileStaysRemoved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "notes"
    folder.mkdir()
    col = path_to_collection_name(str(folder))
    toml = f'[collections]\ncollections = ["{folder!s}"]\n'

    with make_real_app(tmp_path, monkeypatch, toml_content=toml) as (client, _cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        kept, removed = folder / "kept.md", folder / "removed.md"
        kept.write_text("# Otters\n\nOtters hold hands while asleep.\n", encoding="utf-8")
        removed.write_text("# Basalt\n\nBasalt cools in hexagonal columns.\n", encoding="utf-8")
        for path, ttl in ((kept, _DAY_S), (removed, _SHORT_TTL_S)):
            _job(
                client,
                "/ingest",
                headers,
                {"collection": col, "path": str(path), "chunk_scopes": ["team-a"], "chunk_ttl_seconds": ttl},
            )
        patched = client.patch(f"/collections/{col}", json={"default_ttl_seconds": _DEFAULT_TTL_S}, headers=headers)
        assert patched.status_code == 200, f"PATCH: {patched.status_code} {patched.text}"
        tags = _tags(client, col, headers)
        dates = _dates(client, col, headers)
        assert tags == {"kept.md": ["team-a"], "removed.md": ["team-a"]}
        assert set(dates) == {"kept.md", "removed.md"}

        _job(client, f"/collections/{col}/reindex", headers)
        assert (_tags(client, col, headers), _dates(client, col, headers)) == (tags, dates), "after reindex"

        _edit(kept, "# Otters\n\nOtters also juggle pebbles.\n")
        _job(client, "/sync", headers)
        assert (_tags(client, col, headers), _dates(client, col, headers)) == (tags, dates), "after edit and sync"
        assert _found(client, col, "juggle pebbles", "team-a", headers) >= {"kept.md"}
        assert _found(client, col, "juggle pebbles", "team-b", headers) == set()
        assert any("juggle" in r["text"] for r in search(client, col, "juggle pebbles", api_key=api_key))

        expiry = datetime.fromisoformat(dates["removed.md"])
        time.sleep(max(0.0, (expiry - datetime.now(UTC)).total_seconds()) + 0.1)
        _run_cleanup(client, col, headers, "removed.md")

        _job(client, f"/collections/{col}/reindex", headers)
        _job(client, "/sync", headers)
        assert _tags(client, col, headers) == {"kept.md": ["team-a"]}, "the removed file stays removed"
        assert _dates(client, col, headers) == {"kept.md": dates["kept.md"]}
        assert _found(client, col, "Basalt columns", "team-a", headers) <= {"kept.md"}
        assert _found(client, col, "juggle pebbles", "team-a", headers) == {"kept.md"}
        assert _found(client, col, "juggle pebbles", "team-b", headers) == set()

        _edit(removed, "# Basalt\n\nBasalt also forms pillows under water.\n")
        before_return = datetime.now(UTC)
        _job(client, "/sync", headers)
        assert _tags(client, col, headers) == tags, "an edited file returns with its old tags"
        returned = datetime.fromisoformat(_dates(client, col, headers)["removed.md"])
        default = timedelta(seconds=_DEFAULT_TTL_S)
        assert before_return + default <= returned <= datetime.now(UTC) + default, "with a new default expiry"
        assert "removed.md" in _found(client, col, "pillows under water", "team-a", headers)
        assert "removed.md" not in _found(client, col, "pillows under water", "team-b", headers)
