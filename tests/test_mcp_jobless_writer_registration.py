"""MCP ``ingest_file`` / ``ingest_directory`` register as a collection writer for the whole pipeline call.

The tools create no job, so ``DELETE /collections/{name}`` cannot see them in the job store; it consults
``SearchStore.has_active_writer`` instead (CON-12). The registration is taken before the pipeline call, held for all of
it, and released however it ends. A registration the lock refuses is the tools' existing ``store_busy`` error.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._types import IngestResult
from archon_search.store import SearchStore
from tests._fastmcp_stub import stub_mcp_tool
from tests._mcp_ingest_state import ingest_app_state

_COLLECTION = "explicit_col"
_SHORT_LOCK_TIMEOUT_S = 0.05
_BOOM = "pipeline blew up"

_TOOLS = pytest.mark.parametrize("tool_name", ["ingest_directory", "ingest_file"])


def _tool_args(tool_name: str, tmp_path: Path) -> dict[str, Any]:
    document = tmp_path / "doc.md"
    document.write_text("text")
    return {"collection": _COLLECTION, "path": str(document if tool_name == "ingest_file" else tmp_path)}


def _tool(tool_name: str, probe: _Probe) -> Any:
    state = ingest_app_state(probe.pipeline, search_store=probe.pipeline.store)
    return stub_mcp_tool(tool_name, probe.pipeline, _COLLECTION, app_state=state)


class _Probe:
    """A pipeline whose ingest calls record whether the collection had an active writer while they ran."""

    def __init__(self, store: SearchStore, *, error: Exception | None = None) -> None:
        self.active_during_call: list[bool] = []
        self._store = store
        self._error = error
        self.pipeline = MagicMock()
        self.pipeline.store = store
        self.pipeline.ingest_file = AsyncMock(side_effect=self._ingest_file)
        self.pipeline.ingest_directory = AsyncMock(side_effect=self._ingest_directory)

    async def _record(self, collection: str) -> None:
        self.active_during_call.append(self._store.has_active_writer(collection))
        if self._error is not None:
            raise self._error

    async def _ingest_file(self, _path: Path, collection: str, **_kwargs: Any) -> IngestResult:
        await self._record(collection)
        return IngestResult(doc_id="d" * 64, chunks_created=1, status="ok")

    async def _ingest_directory(self, _path: Path, collection: str, **_kwargs: Any) -> list[IngestResult]:
        await self._record(collection)
        return [IngestResult(doc_id="d" * 64, chunks_created=1, status="ok")]


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    """A connected store: the tools check the caller's access to the collection before registering as its writer."""
    connected = SearchStore(tmp_path / "db")
    await connected.connect()
    yield connected
    await connected.disconnect()


@_TOOLS
async def test_tool_is_a_registered_writer_of_its_collection_during_the_pipeline_call_only(
    store: SearchStore, tool_name: str, tmp_path: Path
) -> None:
    probe = _Probe(store)

    await _tool(tool_name, probe)(**_tool_args(tool_name, tmp_path))

    assert probe.active_during_call == [True]
    assert not store.has_active_writer(_COLLECTION)
    assert not store.lock_for(_COLLECTION).locked()


@_TOOLS
async def test_tool_releases_its_registration_when_the_pipeline_raises(
    store: SearchStore, tool_name: str, tmp_path: Path
) -> None:
    probe = _Probe(store, error=RuntimeError(_BOOM))

    result = await _tool(tool_name, probe)(**_tool_args(tool_name, tmp_path))

    assert result["code"] == "internal_error"
    assert probe.active_during_call == [True]
    assert not store.has_active_writer(_COLLECTION)


@_TOOLS
async def test_tool_answers_store_busy_without_calling_the_pipeline_when_the_lock_is_not_acquired(
    store: SearchStore, tool_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", _SHORT_LOCK_TIMEOUT_S)
    probe = _Probe(store)
    lock = store.lock_for(_COLLECTION)
    await lock.acquire()
    try:
        result = await _tool(tool_name, probe)(**_tool_args(tool_name, tmp_path))
    finally:
        lock.release()

    assert result["code"] == "store_busy"
    assert probe.active_during_call == []
    assert not store.has_active_writer(_COLLECTION)
