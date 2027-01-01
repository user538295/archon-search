"""``IngestService`` over a real store and pipeline: a document loaded again is replaced (S4, S5)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from archon_search.config import SearchConfig
from archon_search.server._ingest_admission import reserve_ingest_slot
from archon_search.services.authz import AuthIdentity
from archon_search.services.container import build_ingest_service_from_state
from archon_search.services.ingest_command import IngestCommand, IngestDocument
from tests.integration.conftest import make_real_pipeline

pytestmark = pytest.mark.integration


class _Cache:
    def __init__(self, embedder: object) -> None:
        self.embedder = embedder

    async def get_or_load(self, model: str) -> object:
        return self.embedder


async def test_textIngest_replacesSameSourcePath_laterWins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    state = SimpleNamespace(
        search_store=store, pipeline=pipeline, config=SearchConfig(), embedder_cache=_Cache(pipeline.global_embedder)
    )
    state.collection_runtime = SimpleNamespace(reserve_ingest_slot=lambda: reserve_ingest_slot(state))
    source = str(tmp_path / "note.md")

    async def load(*texts: str) -> list[str]:
        command = IngestCommand(
            collection="docs",
            documents=[IngestDocument(text=text, source_path=source) for text in texts],
            ingested_by="mcp",
            path_kind="any",
        )
        results = await build_ingest_service_from_state(state).ingest(
            command, AuthIdentity(namespace="default", admin=False)
        )
        return [r.status for r in results]

    async def stored() -> list[tuple[str, str]]:
        table = await store._require_connected().open_table("docs")
        return [(row["text"], row["ingested_by"]) for row in await table.query().to_list()]

    try:
        assert await load("first version") == ["ok"]
        assert await load("second version") == ["ok"]
        assert await stored() == [("second version", "mcp")]
        assert await load("third version", "fourth version") == ["ok", "ok"]
        assert await stored() == [("fourth version", "mcp")]
        # Blank text is reported and leaves what was stored.
        assert await load("  ") == ["error"]
        assert await stored() == [("fourth version", "mcp")]
    finally:
        await store.disconnect()
