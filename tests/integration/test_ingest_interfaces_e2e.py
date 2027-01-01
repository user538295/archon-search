"""15-INGEST e2e: one load through an interface, checked through the search a user would run afterwards."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration.conftest import (
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    search,
)

pytestmark = pytest.mark.integration


def test_e2e_mcpDocuments_storedSearchableAndSayMcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: an agent adds prepared text; search finds each document and its records say ``mcp``."""
    otters = {"text": "Otters hold hands while asleep.", "source_path": str(tmp_path / "absent" / "otters.md")}
    basalt = {"text": "Basalt cools in columns.", "source_path": str(tmp_path / "absent" / "basalt.md")}
    documents = [otters, basalt]
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        session = mcp_initialize(client, key)

        results = mcp_tool_call(
            client, key, session, "ingest_documents", {"collection": "notes", "documents": documents}
        )

        assert [(r["source_path"], r["status"]) for r in results] == [(d["source_path"], "ok") for d in documents]
        # The stub embedder returns every stored chunk, so each document's own words must rank it first: only the
        # keyword index can do that.
        for query, document in (("otters asleep", otters), ("basalt columns", basalt)):
            hits = search(client, "notes", query, api_key=key)
            assert hits[0]["source_path"] == document["source_path"]
            assert sorted((h["source_path"], h["text"], h["ingested_by"]) for h in hits) == sorted(
                (d["source_path"], d["text"], "mcp") for d in documents
            )
