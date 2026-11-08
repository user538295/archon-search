"""REST ``POST /search-with-context`` through the real app and a real telemetry writer (S26, ADR 05).

The service records the entry under the label ``search_with_context``; the writer drains its queue when the app lifespan
ends, so the JSONL is read after the ``TestClient`` context exits.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from archon_search._types import SearchResult
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig, TelemetryConfig
from archon_search.constants import DEFAULT_CONTEXT_WINDOW_MAX
from archon_search.jobs.store import JobStore
from archon_search.pipeline import SearchPipelineResult, SearchWithContextResult
from archon_search.server.app import create_app

_QUERY_SENTINEL = "swc-secret-query-text-7731"
_COLLECTION = "col"


def _pipeline() -> MagicMock:
    hit = SearchResult(doc_id="doc1", chunk_id="c1", text="hello", score=0.9, source_path="/a/b.md")
    pipeline = MagicMock()
    pipeline.context_window_max = DEFAULT_CONTEXT_WINDOW_MAX
    pipeline.warmup_models = AsyncMock(return_value=True)
    pipeline.get_collection_meta = AsyncMock(return_value=CollectionMeta(name=_COLLECTION, namespace="default"))
    pipeline.search_with_context = AsyncMock(
        return_value=SearchWithContextResult(
            results=[{"result": hit, "context_before": [], "context_after": []}],
            pipeline_result=SearchPipelineResult(results=[hit], acl_filtered=False),
        )
    )
    return pipeline


def _search_once(tmp_path: Path, *, hash_doc_ids: bool = False) -> list[dict[str, Any]]:
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.telemetry = TelemetryConfig(enabled=True, retention_days=30, hash_doc_ids=hash_doc_ids, log_dir=str(tmp_path / "logs"))
    app = create_app(cfg, JobStore(path=tmp_path / "jobs.json"))
    key = os.environ.get("ARCHON_SEARCH_API_KEY", "")
    with TestClient(app, headers={"Authorization": f"Bearer {key}"}, raise_server_exceptions=False) as client:
        app.state.pipeline = _pipeline()
        response = client.post("/search-with-context", json={"collection": _COLLECTION, "query": _QUERY_SENTINEL})
        assert response.status_code == 200
    lines = [line for path in sorted((tmp_path / "logs").glob("*.jsonl")) for line in path.read_text().splitlines()]
    return [json.loads(line) for line in lines if line.strip()]


def test_swc_rest_search_is_recorded_in_the_telemetry_entries_with_the_swc_label(tmp_path: Path) -> None:
    entries = _search_once(tmp_path)

    swc = [entry for entry in entries if entry["endpoint"] == "search_with_context"]
    assert len(swc) == 1
    assert swc[0]["status"] == "ok"
    assert swc[0]["collection"] == _COLLECTION
    assert swc[0]["result_count"] == 1


def test_swc_rest_entry_hashes_the_hit_doc_ids_when_hash_doc_ids_is_on(tmp_path: Path) -> None:
    (entry,) = [e for e in _search_once(tmp_path, hash_doc_ids=True) if e["endpoint"] == "search_with_context"]

    assert entry["doc_ids_hashed"] is True
    assert "doc1" not in entry["result_doc_ids"]


def test_swc_telemetry_jsonl_never_contains_the_query(tmp_path: Path) -> None:
    _search_once(tmp_path)

    files = list((tmp_path / "logs").glob("*.jsonl"))
    contents = "".join(path.read_text() for path in files)
    assert '"search_with_context"' in contents
    assert _QUERY_SENTINEL not in contents
