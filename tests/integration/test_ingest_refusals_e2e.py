"""What MCP ingest refuses, and what each interface records, on a real server: a call without a collection writes nothing
(S18), a call over the ingest limit changes nothing (S30), and an added folder says which interface added it (S38)."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli.main import main
from tests.integration._collection_helpers import make_folder
from tests.integration.conftest import (
    hold_pipeline_write,
    mcp_headers,
    mcp_initialize,
    mcp_tool_call,
    search,
    serve_real_app,
)

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_POLL_SECONDS = 0.05
_ONE_SLOT = "[ingest]\nmax_concurrent_tasks = 1\n"


def _ingest_arguments(tmp_path: Path) -> dict[str, dict[str, Any]]:
    """One valid call of each ingest tool, without its collection."""
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "inside.txt").write_text("folder text\n")
    return {
        "ingest_file": {"path": str(loose)},
        "ingest_directory": {"path": str(folder)},
        "ingest_documents": {"documents": [{"text": "prepared text", "source_path": str(tmp_path / "doc.md")}]},
    }


def test_e2e_mcpWithoutCollection_writesNothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _ingest_arguments(tmp_path)
    with (
        serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, cfg, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        auth = {"Authorization": f"Bearer {key}"}
        session = mcp_initialize(client, key)

        def stored() -> tuple[list[str], Any, Any]:
            """The tables on disk, the collections and the jobs: every place an ingest leaves a trace."""
            tables = sorted(path.name for path in Path(cfg.db_path).glob("*.lance"))
            collections = client.get("/collections/", headers=auth).json()
            return tables, collections, client.get("/jobs", headers=auth).json()["items"]

        before = stored()
        for tool, arguments in calls.items():
            response = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
                headers=mcp_headers(key, session),
            )
            data = [line[5:] for line in response.text.split("\n") if line.startswith("data:")]
            refused = json.loads(data[-1])["result"]
            assert refused["isError"] is True, tool
            error, argument, reason = refused["content"][0]["text"].splitlines()[:3]
            assert (error, argument) == (f"1 validation error for call[{tool}]", "collection"), tool
            assert reason.strip().startswith("Missing required argument [type=missing_argument, "), reason

        assert stored() == before


def test_e2e_mcpAtIngestLimit_busyNothingChanges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _ingest_arguments(tmp_path)
    with (
        serve_real_app(tmp_path, monkeypatch, toml_content=_ONE_SLOT, mcp_enabled=True) as (base_url, cfg, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as holder,
    ):
        auth = {"Authorization": f"Bearer {key}"}
        session = mcp_initialize(client, key)
        holder_session = mcp_initialize(holder, key)

        def call(tool: str) -> Any:
            return mcp_tool_call(client, key, session, tool, {"collection": "docs", **calls[tool]})

        def stored() -> tuple[list[str], Any, Any, Any]:
            tables = sorted(path.name for path in Path(cfg.db_path).glob("*.lance"))
            collections = client.get("/collections/", headers=auth).json()
            documents = client.get("/collections/docs/documents", headers=auth).json()
            return tables, collections, documents, client.get("/jobs", headers=auth).json()["items"]

        assert call("ingest_file")["status"] == "ok"  # something a refused call could replace or add to
        entered, release = hold_pipeline_write(monkeypatch, "ingest_documents")
        with ThreadPoolExecutor(max_workers=1) as pool:
            holding = pool.submit(
                mcp_tool_call, holder, key, holder_session, "ingest_documents",
                {"collection": "holder", **calls["ingest_documents"]},
            )
            try:
                assert entered.wait(_DEADLINE_SECONDS), "the holding ingest never reached the pipeline"
                (tmp_path / "loose.txt").write_text("changed text\n")
                before = stored()
                for tool in calls:
                    assert call(tool) == {
                        "error": "too many ingest jobs are running; retry later",
                        "code": "ingest_busy",
                    }, tool
                assert stored() == before
            finally:
                release.set()
            assert [r["status"] for r in holding.result(_DEADLINE_SECONDS)] == ["ok"]

        # With the slot free again the same calls do change the collection.
        assert call("ingest_file")["status"] == "ok"
        for tool in ("ingest_directory", "ingest_documents"):
            assert [r["status"] for r in call(tool)] == ["ok"], tool
        assert client.get("/collections/docs/documents", headers=auth).json()["total"] == len(calls)


def test_e2e_addCollection_recordsPerInterface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folders = {name: make_folder(tmp_path, name) for name in ("byrest", "bymcp", "bycli")}
    monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", _POLL_SECONDS)
    with (
        serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, _, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        auth = {"Authorization": f"Bearer {key}"}

        def wait_done(job_id: str) -> None:
            deadline = time.monotonic() + _DEADLINE_SECONDS
            while (job := client.get(f"/jobs/{job_id}", headers=auth).json())["status"] != "DONE":
                assert job["status"] in ("PENDING", "RUNNING") and time.monotonic() < deadline, job
                time.sleep(_POLL_SECONDS)

        response = client.post("/collections/", json={"path": folders["byrest"]}, headers=auth)
        assert response.status_code == 202, response.text
        wait_done(response.json()["job_id"])

        session = mcp_initialize(client, key)
        wait_done(mcp_tool_call(client, key, session, "add_collection", {"path": folders["bymcp"]})["job_id"])

        added = CliRunner().invoke(
            main, ["collection", "add", folders["bycli"], "--wait", "--api-url", base_url, "--api-key", key]
        )
        assert added.exit_code == 0, added.output

        recorded = {
            name: {item["ingested_by"] for item in search(client, name, "document text", api_key=key)}
            for name in folders
        }
        # REST without ``X-Ingested-By`` and the CLI record what they did before; only MCP is new.
        assert recorded == {"byrest": {"http"}, "bymcp": {"mcp"}, "bycli": {"cli"}}
