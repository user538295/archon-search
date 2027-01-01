"""``archon-search collection reindex-metadata`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli import _helpers
from archon_search.cli.collection import collection
from archon_search.store import SearchStore
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import (
    make_folder,
    persisting,
    stored_rows,
    until,
)
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration

_STALE = "2000-01-01T00:00:00.000000Z"


def _make_stale(client: TestClient, name: str) -> None:
    """Age ``updated_at`` of every stored row in place: no file event, so the watcher cannot repair it."""
    store = client.app.state.search_store

    async def age() -> None:
        table = await store._require_connected().open_table(name)
        await table.update(updates={"updated_at": _STALE})

    client.portal.call(age)


def _updated_at(client: TestClient, name: str) -> set[str]:
    return {row["updated_at"] for row in stored_rows(client, name)}


def _settled(client: TestClient, key: str, job_id: str) -> dict[str, Any]:
    """The job as ``GET /jobs/{id}`` answers it once it ended."""
    job: dict[str, Any] = {}

    def ended() -> bool:
        job.update(client.get(f"/jobs/{job_id}", headers={"Authorization": f"Bearer {key}"}).json())
        return job["status"] in {"DONE", "FAILED", "CANCELLED"}

    until(ended, f"job {job_id} ended")
    return job


def test_refreshCli_realApp_jsonWaitAndNotFound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    folder = make_folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        persisting(client, tmp_path, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            added = cli.invoke(collection, ["add", folder, "--wait"])
            assert added.exit_code == 0, added.output

            waited = cli.invoke(collection, ["reindex-metadata", "docs", "--wait", "--json"])
            submitted = cli.invoke(collection, ["reindex-metadata", "docs", "--dry-run", "--json"])
            missing = cli.invoke(collection, ["reindex-metadata", "nope", "--wait", "--json"])

    assert waited.exit_code == 0, waited.output
    job = json.loads(waited.stdout)
    assert job["status"] == "DONE"
    assert job["result"]["processed"] > 0
    assert submitted.exit_code == 0, submitted.output
    assert json.loads(submitted.stdout)["job_id"] != job["job_id"]
    assert (missing.exit_code, missing.stdout) == (1, "")
    assert missing.stderr.startswith("Error: ")
    assert "nope" in missing.stderr


@pytest.mark.parametrize("wait", [False, True], ids=["noWait", "wait"])
def test_e2e_cliRefreshJson_successRefusalFailedJob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wait: bool
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    folder = make_folder(tmp_path, "docs")
    flags = ["--json", "--wait"] if wait else ["--json"]
    real_refresh = SearchStore.reindex_metadata
    release = threading.Event()

    async def held_refresh(self: SearchStore, *args: Any, **kwargs: Any) -> Any:
        assert await asyncio.to_thread(release.wait, 10), "the held refresh was never released"
        return await real_refresh(self, *args, **kwargs)

    async def failing_refresh(self: SearchStore, *args: Any, **kwargs: Any) -> Any:
        raise OSError("injected: disk full")

    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        persisting(client, tmp_path, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            added = cli.invoke(collection, ["add", folder, "--wait"])
            assert added.exit_code == 0, added.output

            def refresh(name: str = "docs"):
                return cli.invoke(collection, ["reindex-metadata", name, *flags])

            # Success.
            _make_stale(client, "docs")
            succeeded = refresh()
            assert succeeded.exit_code == 0, succeeded.output
            ticket = json.loads(succeeded.stdout)
            done = _settled(client, key, ticket["job_id"])
            assert ticket["status"] == ("DONE" if wait else "RUNNING")
            assert done["status"] == "DONE"
            assert done["result"]["updated"] > 0
            if wait:
                assert ticket == done
            assert _STALE not in _updated_at(client, "docs")

            # Refusals: unknown name, and a refresh already running.
            _make_stale(client, "docs")
            missing = refresh("nope")
            assert (missing.exit_code, missing.stdout) == (1, ""), missing.output
            assert "Error: " in missing.stderr and "nope" in missing.stderr

            with monkeypatch.context() as patched:
                patched.setattr(SearchStore, "reindex_metadata", held_refresh)
                try:
                    running = cli.invoke(collection, ["reindex-metadata", "docs", "--json"])
                    assert running.exit_code == 0, running.output
                    busy = refresh()
                    assert (busy.exit_code, busy.stdout) == (1, ""), busy.output
                    assert "Error: " in busy.stderr and "in progress" in busy.stderr
                    assert _updated_at(client, "docs") == {_STALE}
                finally:
                    release.set()
                assert _settled(client, key, json.loads(running.stdout)["job_id"])["status"] == "DONE"

            # Failed job.
            _make_stale(client, "docs")
            with monkeypatch.context() as patched:
                patched.setattr(SearchStore, "reindex_metadata", failing_refresh)
                failed = refresh()
                ticket = json.loads(failed.stdout)
                ended = _settled(client, key, ticket["job_id"])
            assert ended["status"] == "FAILED"
            assert ended["error"]
            assert "injected" not in ended["error"]
            if wait:
                assert failed.exit_code == 1, failed.output
                assert ticket == ended
                assert f"Job FAILED: {ended['error']}" in failed.stderr
            else:  # the submission succeeded; only the job failed
                assert failed.exit_code == 0, failed.output
                assert ticket["status"] == "RUNNING"
            assert _updated_at(client, "docs") == {_STALE}


def test_reindexCli_realApp_doneCounts_partialFailureExit1_refusalText(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    folder = make_folder(tmp_path, "docs")
    (Path(folder) / "bad.txt").write_text("a document that will fail to be written.\n")
    real_ingest = SearchStore.ingest_chunks

    async def failing_for_bad(self: SearchStore, collection_name: str, chunks: list, **kwargs: Any) -> Any:
        if any(chunk.source_path.endswith("bad.txt") for chunk in chunks):
            raise OSError("injected: disk full")
        return await real_ingest(self, collection_name, chunks, **kwargs)

    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        persisting(client, tmp_path, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            added = cli.invoke(collection, ["add", folder, "--wait"])
            assert added.exit_code == 0, added.output

            done = cli.invoke(collection, ["reindex", "docs", "--wait"])
            with monkeypatch.context() as patched:
                patched.setattr(SearchStore, "ingest_chunks", failing_for_bad)
                failed = cli.invoke(collection, ["reindex", "docs", "--wait"])
            refused = cli.invoke(collection, ["reindex", "nope", "--wait"])
            detail = client.post("/collections/nope/reindex").json()["detail"]

    assert done.exit_code == 0, done.output
    assert "Reindex complete for 'docs': 2 files succeeded, 0 failed.\n" in done.stdout
    assert failed.exit_code == 1, failed.output
    assert "Reindex complete" not in failed.stdout
    assert failed.stderr.endswith(
        "Job FAILED: reindex failed for some files; see the server log for details\n1 files succeeded, 1 failed.\n"
    ), failed.stderr
    assert (refused.exit_code, refused.stdout, refused.stderr) == (1, "", f"Error: {detail}\n")
