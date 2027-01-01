"""Smoke tests: the file-details refresh (S39) and the reindex (S1, S2) through REST, MCP and the CLI on a real server.

Real ``archon-search serve`` subprocess with real models (``smoke_server``). The collection has its own unique name and
is deleted again, so the shared ``smoke`` collection is left as it was.
"""

from __future__ import annotations

import gc
import json
import os
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from tests.smoke.conftest import SmokeServer, _wait_for_job

pytestmark = pytest.mark.xdist_group("smoke_e2e")

_HTTP_TIMEOUT_S = 60.0
_MCP_CALL_TIMEOUT_S = 60.0
_CLI_RUN_TIMEOUT_S = 120

_SCOPES = ["user:alice", "team:docs"]
#: File name -> text. Each text is also the query that must find it.
_TEXTS = {
    "otters.md": "Otters hold hands while asleep so the current does not pull them apart.",
    "basalt.txt": "Cooling basalt cracks into tall hexagonal columns.",
}


def _headers(server: SmokeServer) -> dict[str, str]:
    return {"Authorization": f"Bearer {server.api_key}"}


def _get(server: SmokeServer, path: str) -> dict[str, Any]:
    response = httpx.get(f"{server.base_url}{path}", headers=_headers(server), timeout=_HTTP_TIMEOUT_S)
    assert response.status_code == 200, response.text
    return response.json()


def _details(server: SmokeServer, collection: str, paths: list[str]) -> dict[str, dict[str, Any]]:
    """``source_path`` -> the file details and tags a search hit of that document reports."""
    details = {}
    for path in paths:
        response = httpx.post(
            f"{server.base_url}/search",
            json={"collection": collection, "query": _TEXTS[Path(path).name]},
            headers=_headers(server),
            timeout=_HTTP_TIMEOUT_S,
        )
        assert response.status_code == 200, response.text
        hits = [hit for hit in response.json()["results"] if hit["source_path"] == path]
        assert hits, response.text
        details[path] = {key: hits[0][key] for key in ("file_type", "indexed_at", "updated_at", "ingested_by")}
    listed = _get(server, f"/collections/{collection}/documents")["items"]
    for item in listed:
        details[item["source_path"]]["scopes"] = item["scopes"]
    return details


def _expiries(server: SmokeServer, collection: str) -> dict[str, str]:
    items = _get(server, f"/collections/{collection}/expiring?within_hours=48")["items"]
    return {item["source_path"]: item["earliest_expires_at"] for item in items}


async def _mcp_refresh(server: SmokeServer, arguments: dict[str, Any]) -> dict[str, Any]:
    """``reindex_metadata`` answers a job ticket; ``get_job`` reads the ended job."""
    transport = StreamableHttpTransport(f"{server.base_url}/mcp/", headers=_headers(server))
    async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
        ticket = (await mcp.call_tool("reindex_metadata", arguments)).structured_content
        assert ticket and "job_id" in ticket, ticket  # a refusal is one ``{error, code}`` dict
        _wait_for_job(server, ticket["job_id"])
        job = (await mcp.call_tool("get_job", {"job_id": ticket["job_id"]})).structured_content
    gc.collect()
    assert job is not None
    return job


def _rest_refresh(server: SmokeServer, collection: str, body: dict[str, Any]) -> dict[str, Any]:
    response = httpx.post(
        f"{server.base_url}/collections/{collection}/reindex-metadata",
        json=body,
        headers=_headers(server),
        timeout=_HTTP_TIMEOUT_S,
    )
    assert response.status_code == 202, response.text
    return _wait_for_job(server, response.json()["job_id"])


def _cli_refresh(server: SmokeServer, collection: str, *options: str) -> dict[str, Any]:
    """``archon-search collection reindex-metadata ... --wait --json``: the finished job on stdout and exit 0."""
    return json.loads(_cli(server, "reindex-metadata", collection, *options, "--wait", "--json").stdout)


def _cli(server: SmokeServer, *arguments: str) -> subprocess.CompletedProcess[str]:
    """``archon-search collection ...`` against *server*; it must exit 0."""
    completed = subprocess.run(
        [
            "uv", "run", "archon-search", "collection", *arguments,
            "--api-url", server.base_url, "--api-key", server.api_key,
        ],
        capture_output=True,
        text=True,
        timeout=_CLI_RUN_TIMEOUT_S,
        check=False,
    )
    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    return completed


@contextmanager
def _tagged_collection(server: SmokeServer, collection: str, folder: Path) -> Iterator[None]:
    """*folder* ingested into *collection* with tags and an expiry date; the collection is deleted on the way out."""
    try:
        response = httpx.post(
            f"{server.base_url}/ingest",
            json={"collection": collection, "path": str(folder), "chunk_scopes": _SCOPES, "chunk_ttl_seconds": 86400},
            headers=_headers(server),
            timeout=_HTTP_TIMEOUT_S,
        )
        assert response.status_code == 202, response.text
        job = _wait_for_job(server, response.json()["job_id"])
        assert job["status"] == "DONE", job
        yield
    finally:
        deleted = httpx.delete(
            f"{server.base_url}/collections/{collection}", headers=_headers(server), timeout=_HTTP_TIMEOUT_S
        )
        assert deleted.status_code in (200, 204, 404), deleted.text


async def _mcp_reindex(server: SmokeServer, collection: str) -> dict[str, Any]:
    """``reindex_collection`` answers a job ticket; waits over REST, then reads the ended job with ``get_job``."""
    transport = StreamableHttpTransport(f"{server.base_url}/mcp/", headers=_headers(server))
    async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
        ticket = (await mcp.call_tool("reindex_collection", {"collection": collection})).structured_content
        assert ticket and "job_id" in ticket, ticket  # a refusal is one ``{error, code}`` dict
        _wait_for_job(server, ticket["job_id"])
        job = (await mcp.call_tool("get_job", {"job_id": ticket["job_id"]})).structured_content
    gc.collect()
    assert job is not None
    return job


def _add_collection(server: SmokeServer, folder: Path) -> None:
    """*folder* added as a collection named after it, so it is the collection's configured source folder."""
    response = httpx.post(
        f"{server.base_url}/collections/", json={"path": str(folder)}, headers=_headers(server), timeout=_HTTP_TIMEOUT_S
    )
    assert response.status_code == 202, response.text
    job = _wait_for_job(server, response.json()["job_id"])
    assert job["status"] == "DONE", job


def _rest_reindex(server: SmokeServer, collection: str) -> dict[str, Any]:
    response = httpx.post(
        f"{server.base_url}/collections/{collection}/reindex", headers=_headers(server), timeout=_HTTP_TIMEOUT_S
    )
    assert response.status_code == 202, response.text
    return _wait_for_job(server, response.json()["job_id"])


async def test_smoke_reindex_onARunningServer_realModels(smoke_server, tmp_path) -> None:
    """S1, S2: an agent, a REST client and a CLI operator reindex the same folder with the real model and read the same
    job; tags and expiry dates survive the re-read."""
    collection = f"smoke_reindex_{uuid.uuid4().hex[:8]}"  # the name the server derives from the folder
    folder = tmp_path.resolve() / collection
    folder.mkdir()
    for name, text in _TEXTS.items():
        (folder / name).write_text(text)
    paths = [str(folder / name) for name in _TEXTS]
    counts = {"unit": "files", "succeeded": len(paths), "failed": 0}
    line = f"Reindex complete for '{collection}': {len(paths)} files succeeded, 0 failed."
    _add_collection(smoke_server, folder)

    with _tagged_collection(smoke_server, collection, folder):
        before = _details(smoke_server, collection, paths)
        expiries = _expiries(smoke_server, collection)

        jobs = [await _mcp_reindex(smoke_server, collection), _rest_reindex(smoke_server, collection)]
        jobs.append(json.loads(_cli(smoke_server, "reindex", collection, "--wait", "--json").stdout))
        for job in jobs:
            assert (job["status"], job["result"], job["error"]) == ("DONE", counts, None), job
        assert line in _cli(smoke_server, "reindex", collection, "--wait").stdout.splitlines()

        # Every file was read again (``_details`` finds each by a real-model search), with its tags and expiry date.
        after = _details(smoke_server, collection, paths)
        for path in paths:
            assert after[path]["indexed_at"] > before[path]["indexed_at"], path
            assert after[path]["ingested_by"] == "reindex", path
            assert after[path]["scopes"] == before[path]["scopes"] == sorted(_SCOPES), path
        assert _expiries(smoke_server, collection) == expiries


async def test_smoke_refreshMetadata_onARunningServer(smoke_server, tmp_path) -> None:
    """S39: REST, MCP and the CLI refresh the same file details, with and without ``normalize_timestamps``."""
    collection = f"smoke-reindex-{uuid.uuid4().hex[:8]}"
    folder = tmp_path.resolve() / "folder"
    folder.mkdir()
    for name, text in _TEXTS.items():
        (folder / name).write_text(text)
    paths = [str(folder / name) for name in _TEXTS]

    with _tagged_collection(smoke_server, collection, folder):
        before = _details(smoke_server, collection, paths)
        expiries = _expiries(smoke_server, collection)
        assert sorted(expiries) == sorted(paths)
        assert [details["scopes"] for details in before.values()] == [sorted(_SCOPES)] * len(paths)

        # A changed file time is what the refresh has to pick up; a preview writes nothing.
        os.utime(paths[0], (0, 0))
        preview = await _mcp_refresh(smoke_server, {"collection": collection, "dry_run": True})
        assert preview["status"] == "DONE", preview
        chunks = preview["result"]["processed"]
        assert (chunks, preview["result"]["updated"]) == (len(paths), 0), preview
        assert _details(smoke_server, collection, paths) == before

        rounds = [(interface, normalize) for normalize in (True, False) for interface in ("rest", "mcp", "cli")]
        for day, (interface, normalize) in enumerate(rounds, start=1):
            touched = datetime(2030, 1, day, 12, 30, 45, tzinfo=UTC).timestamp()
            for path in paths:
                os.utime(path, (touched, touched))
            if interface == "rest":
                job = _rest_refresh(smoke_server, collection, {} if normalize else {"normalize_timestamps": False})
            elif interface == "mcp":
                arguments = {} if normalize else {"normalize_timestamps": False}
                job = await _mcp_refresh(smoke_server, {"collection": collection, **arguments})
            else:
                options = [] if normalize else ["--no-normalize-timestamps"]
                job = _cli_refresh(smoke_server, collection, *options)

            assert job["status"] == "DONE", (interface, normalize, job)
            assert (job["result"]["processed"], job["result"]["updated"], job["result"]["warnings"]) == (
                chunks,
                chunks,
                [],
            ), (interface, normalize, job)
            updated_at = f"2030-01-0{day}T12:30:45" + (".000000Z" if normalize else "+00:00")
            expected = {path: {**before[path], "updated_at": updated_at} for path in paths}
            assert _details(smoke_server, collection, paths) == expected, (interface, normalize)
            assert _expiries(smoke_server, collection) == expiries, (interface, normalize)
