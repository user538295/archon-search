"""A directory over ``[ingest].max_discovered_files`` fails its REST job and its MCP call with the curated text (SecReview #7d)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._types import IngestTooManyFilesError
from archon_search.config import SearchConfig
from archon_search.jobs.model import JobStatus
from archon_search.jobs.store import JobStore
from archon_search.server.routes_jobs import IngestRequest
from tests._fastmcp_stub import stub_mcp_tool
from tests._ingest_job import run_ingest_job_of
from tests._mcp_ingest_state import ingest_app_state

_LIMIT = 7


@pytest.mark.asyncio
async def test_rest_job_fails_with_the_curated_text(tmp_path: Path) -> None:
    search_store = MagicMock()
    search_store.get_collection_meta = AsyncMock(return_value=None)
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock()
    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(side_effect=IngestTooManyFilesError(_LIMIT))
    job_store = JobStore(path=tmp_path / "jobs.json")
    body = IngestRequest(collection="docs", path=str(tmp_path))
    job = job_store.create(namespace="default", collection="docs", path=str(tmp_path))

    await run_ingest_job_of(
        job.job_id, job_store, body,
        search_store=search_store, embedder_cache=embedder_cache, pipeline=pipeline, config=SearchConfig(),
    )

    finished = job_store.get(job.job_id)
    assert finished is not None
    assert finished.status is JobStatus.FAILED
    assert finished.error == str(IngestTooManyFilesError(_LIMIT))
    assert "max_discovered_files" in (finished.error or "")


@pytest.mark.asyncio
async def test_mcp_ingest_directory_reports_the_limit(tmp_path: Path) -> None:
    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(side_effect=IngestTooManyFilesError(_LIMIT))
    tool = stub_mcp_tool("ingest_directory", pipeline, "col", app_state=ingest_app_state(pipeline))

    result = await tool(path=str(tmp_path), collection="col")

    assert result["code"] == "validation_error"
    assert result["error"] == str(IngestTooManyFilesError(_LIMIT))
