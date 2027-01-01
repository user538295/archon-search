"""The MCP ``update_collection`` adapter (roadmap S13, C4): its input schema, its answers and its coded errors.

The rules of the change are ``CollectionsService.update``'s (``tests/services/test_collections_service_update.py``);
these tests call the tool through a real ``FastMCP`` client, over the service and a stand-in store.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastmcp import Client, FastMCP
from pydantic import BaseModel, ValidationError

from archon_search.jobs.store import JobStatus, JobStore
from archon_search.server.mcp import (
    INTERNAL_ERROR_DETAIL,
    SCHEMA_VALIDATION_DETAIL,
    create_app,
)
from archon_search.services.authz import AuthIdentity
from tests._fastmcp_stub import stubbed_fastmcp
from tests.services.test_collections_service_update import _folders, _row, _UpdateStore

_MODEL_B = "sentence-transformers/all-MiniLM-L6-v2"  # the size of the stored vectors
_SECRET = "/secret/lancedb/path"
_RANGE = {"error": "default_ttl_seconds must be between 1 and 2147483647", "code": "validation_error"}


def _app(store: _UpdateStore, tmp_path: Path, job_store: JobStore | None = None) -> FastMCP:
    pipeline = MagicMock()
    pipeline.store = store
    return create_app(pipeline, "default", config=_folders(tmp_path, "docs"), job_store=job_store)


@asynccontextmanager
async def _client(app: FastMCP) -> AsyncIterator[Client]:
    identity = AuthIdentity(namespace="default", admin=False)
    with patch("archon_search.server.mcp._get_request_identity", return_value=identity):
        async with Client(app) as client:
            yield client


async def _update(client: Client, name: str = "docs", **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool("update_collection", {"collection_name": name, **arguments})
    return result.structured_content


def test_mcp_tool_count_is_26_without_key_store() -> None:
    """create_app must register exactly 26 tools without a key store."""
    with stubbed_fastmcp():
        from archon_search.server import mcp as mcp_module

        app = mcp_module.create_app(MagicMock(), "default", job_store=MagicMock())

    assert len(app.tools) == 26, f"Expected 26 tools, got {len(app.tools)}: {list(app.tools)}"


async def test_mcpUpdate_schemaAndOmittedVersusNull(tmp_path: Path) -> None:
    store = _UpdateStore([_row()], chunks={"docs": 3})

    async with _client(_app(store, tmp_path)) as client:
        schema = next(t for t in await client.list_tools() if t.name == "update_collection").input_schema
        omitted = await _update(client, embedding_model=_MODEL_B)
        null_model = await _update(client, embedding_model=None)
        removed = await _update(client, default_ttl_seconds=None)

    assert schema["required"] == ["collection_name"]
    assert set(schema["properties"]) == {"collection_name", "embedding_model", "default_ttl_seconds"}
    assert schema["properties"]["embedding_model"]["default"] is None
    expiry = schema["properties"]["default_ttl_seconds"]
    assert "default" not in expiry
    assert {option["type"] for option in expiry["anyOf"]} == {"integer", "null"}
    assert (omitted["pending_embedding_model"], omitted["default_ttl_seconds"]) == (_MODEL_B, 60)
    assert (null_model["pending_embedding_model"], null_model["default_ttl_seconds"]) == (_MODEL_B, 60)
    assert (removed["pending_embedding_model"], removed["default_ttl_seconds"]) == (_MODEL_B, None)
    assert [row.default_ttl_seconds for row in store.writes] == [60, None]


async def test_mcpUpdate_codedErrors(tmp_path: Path) -> None:
    jobs = JobStore(path=tmp_path / "jobs.json")
    job = jobs.create_reindex("docs")
    jobs.update(job.job_id, status=JobStatus.RUNNING)
    store = _UpdateStore([_row(reindex_job_id=job.job_id)], chunks={"docs": 3})
    app = _app(store, tmp_path, jobs)
    try:

        class _Model(BaseModel):
            field: int

        _Model.model_validate({"field": _SECRET})
    except ValidationError as error:
        schema_error = error

    async with _client(app) as client:
        assert await _update(client, "nope", default_ttl_seconds=5) == {
            "error": "Collection 'nope' not found",
            "code": "not_found",
        }
        for refused in (True, False, 0, 2147483648):
            assert await _update(client, default_ttl_seconds=refused) == _RANGE, refused
        unknown = await _update(client, embedding_model="no-such-model")
        assert unknown["code"] == "validation_error"
        assert unknown["error"].startswith("unsupported model 'no-such-model'; supported: ")
        assert await _update(client, embedding_model=_MODEL_B) == {
            "error": "reindex in progress; wait for job to complete before changing embedding model",
            "code": "conflict",
        }
        assert store.writes == []

        for accepted in (1, 2147483647):
            assert (await _update(client, default_ttl_seconds=accepted))["default_ttl_seconds"] == accepted

        store.busy = True
        assert await _update(client, default_ttl_seconds=5) == {
            "error": "collection is busy with another write; retry later",
            "code": "store_busy",
        }
        store.busy, store.fail_locked_read = False, True
        assert await _update(client, default_ttl_seconds=5) == {
            "error": "service unavailable: metadata store could not be reached",
            "code": "metadata_store_error",
        }
        store.fail_locked_read = False

        with patch("archon_search.server.mcp.render_collection_detail", side_effect=schema_error):
            assert await _update(client) == {"error": SCHEMA_VALIDATION_DETAIL, "code": "schema_validation_error"}

        store.update_collection_meta = AsyncMock(side_effect=OSError(_SECRET))
        assert await _update(client, default_ttl_seconds=5) == {
            "error": INTERNAL_ERROR_DETAIL,
            "code": "internal_error",
        }
