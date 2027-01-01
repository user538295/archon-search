"""Smoke test: prepared text and a server folder ingested through REST, MCP and the CLI on a real server (S1, S2, S3).

Real ``archon-search serve`` subprocess with real models (``smoke_server``). Every collection has its own unique name and
is deleted again, so the shared ``smoke`` collection is left as it was.
"""

from __future__ import annotations

import gc
import json
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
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

#: File name (or last ``source_path`` segment) -> text. Each text is also the query that must find it.
_TEXTS = {
    "otters.md": "Otters hold hands while asleep so the current does not pull them apart.",
    "basalt.md": "Cooling basalt cracks into tall hexagonal columns.",
}


def _headers(server: SmokeServer) -> dict[str, str]:
    return {"Authorization": f"Bearer {server.api_key}"}


@contextmanager
def _collections(server: SmokeServer, *roles: str) -> Iterator[list[str]]:
    """A unique collection name per role; each is deleted on the way out, if the test got as far as creating it."""
    run = uuid.uuid4().hex[:8]
    names = [f"smoke-ingest-{role}-{run}" for role in roles]
    try:
        yield names
    finally:
        failed = {}
        for name in names:
            response = httpx.delete(f"{server.base_url}/collections/{name}", headers=_headers(server), timeout=_HTTP_TIMEOUT_S)
            if response.status_code not in (200, 204, 404):
                failed[name] = (response.status_code, response.text)
        assert not failed, failed


def _rest_ingest(server: SmokeServer, body: dict[str, Any]) -> None:
    """``POST /ingest`` answers a job ticket; wait for the job to end ``DONE`` with everything added."""
    response = httpx.post(f"{server.base_url}/ingest", json=body, headers=_headers(server), timeout=_HTTP_TIMEOUT_S)
    assert response.status_code == 202, response.text
    job = _wait_for_job(server, response.json()["job_id"])
    assert job["status"] == "DONE", job
    assert not job["result"].get("file_results"), job


def _cli_ingest(server: SmokeServer, collection: str, *source: str) -> None:
    """``archon-search ingest ... --wait``: the ticket, then the completion line and exit 0."""
    completed = subprocess.run(
        [
            "uv", "run", "archon-search", "ingest", *source, "--collection", collection, "--wait",
            "--api-url", server.base_url, "--api-key", server.api_key,
        ],
        capture_output=True,
        text=True,
        timeout=_CLI_RUN_TIMEOUT_S,
        check=False,
    )
    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert "Ingest job submitted: " in completed.stdout
    assert f"Ingest complete for '{collection}'." in completed.stdout


async def _mcp_ingest(server: SmokeServer, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """One MCP ingest tool call, which waits and answers one result per file or document, all added."""
    transport = StreamableHttpTransport(f"{server.base_url}/mcp/", headers=_headers(server))
    async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
        result = await mcp.call_tool(tool, arguments)
    gc.collect()
    payload = result.structured_content
    assert payload is not None, result
    results = payload.get("result", payload)
    assert isinstance(results, list), payload  # a refusal is one ``{error, code}`` dict
    assert [(item["status"], item["error"]) for item in results] == [("ok", None)] * len(results), results
    return results


def _stored(server: SmokeServer, collection: str) -> dict[str, int]:
    """``source_path`` -> chunk count of every document in *collection*."""
    response = httpx.get(f"{server.base_url}/collections/{collection}/documents", headers=_headers(server), timeout=_HTTP_TIMEOUT_S)
    assert response.status_code == 200, response.text
    return {item["source_path"]: item["chunk_count"] for item in response.json()["items"]}


def _found(server: SmokeServer, collection: str, query: str, source_path: str) -> tuple[str, str]:
    """``(text, ingested_by)`` of the hit of *source_path* for *query*."""
    response = httpx.post(
        f"{server.base_url}/search",
        json={"collection": collection, "query": query},
        headers=_headers(server),
        timeout=_HTTP_TIMEOUT_S,
    )
    assert response.status_code == 200, response.text
    hits = [hit for hit in response.json()["results"] if hit["source_path"] == source_path]
    assert hits, response.text
    return hits[0]["text"], hits[0]["ingested_by"]


def _assert_records(server: SmokeServer, collection: str, paths: list[str], ingested_by: str) -> None:
    """*collection* holds exactly *paths*, each searchable with its own text and recorded as *ingested_by*."""
    assert sorted(_stored(server, collection)) == sorted(paths)
    for path in paths:
        text = _TEXTS[Path(path).name]
        found_text, found_by = _found(server, collection, text, path)
        assert (found_text.strip(), found_by) == (text, ingested_by)


async def test_smoke_ingest_documentsAndFolder_onAllThree(smoke_server, tmp_path) -> None:
    """S1-S3: prepared text and one server folder load the same through REST, MCP and the CLI, each recorded as such."""
    root = tmp_path.resolve()
    folder = root / "folder"
    folder.mkdir()
    for name, text in _TEXTS.items():
        (folder / name).write_text(text)
    folder_paths = [str(folder / name) for name in _TEXTS]
    # Prepared text: these paths name no file, so the server has only what the request carries.
    documents = [{"text": text, "source_path": str(root / "virtual" / name)} for name, text in _TEXTS.items()]
    document_paths = [document["source_path"] for document in documents]
    documents_file = root / "documents.json"
    documents_file.write_text(json.dumps(documents))

    with _collections(smoke_server, "docs-rest", "docs-mcp", "docs-cli", "dir-rest", "dir-mcp", "dir-cli") as names:
        docs_rest, docs_mcp, docs_cli, dir_rest, dir_mcp, dir_cli = names

        # S1, S2: prepared text.
        _rest_ingest(smoke_server, {"collection": docs_rest, "documents": documents})
        results = await _mcp_ingest(smoke_server, "ingest_documents", {"collection": docs_mcp, "documents": documents})
        assert [item["source_path"] for item in results] == document_paths  # list order
        _cli_ingest(smoke_server, docs_cli, "--documents", str(documents_file))
        _assert_records(smoke_server, docs_rest, document_paths, "http")
        _assert_records(smoke_server, docs_mcp, document_paths, "mcp")
        _assert_records(smoke_server, docs_cli, document_paths, "cli")
        assert _stored(smoke_server, docs_rest) == _stored(smoke_server, docs_mcp) == _stored(smoke_server, docs_cli)

        # S3: a server folder.
        _rest_ingest(smoke_server, {"collection": dir_rest, "path": str(folder)})
        results = await _mcp_ingest(smoke_server, "ingest_directory", {"collection": dir_mcp, "path": str(folder)})
        assert [item["source_path"] for item in results] == sorted(folder_paths)
        _cli_ingest(smoke_server, dir_cli, "--path", str(folder))
        _assert_records(smoke_server, dir_rest, folder_paths, "http")
        _assert_records(smoke_server, dir_mcp, folder_paths, "mcp")
        _assert_records(smoke_server, dir_cli, folder_paths, "cli")
        assert _stored(smoke_server, dir_rest) == _stored(smoke_server, dir_mcp) == _stored(smoke_server, dir_cli)
