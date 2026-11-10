"""The MCP ``route`` tool on the real app: real store and pipeline, stubbed embedder, the tool called through ``/mcp``."""
from __future__ import annotations

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from archon_search.router import MultiCollectionRouter
from archon_search.services import route_service as route_service_module
from tests.integration.conftest import (
    ingest_file_via_path,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = pytest.mark.integration

_NS_A = "route-ns-a"
_NS_B = "route-ns-b"
_QUERY = "payments and shipping"
_ROUTE_FAILED = {"error": "route failed", "code": "internal_error"}


def _ingest(client: Any, key: str, tmp_path: Path, *names: str) -> None:
    for name in names:
        path = tmp_path / f"{name}.txt"
        path.write_text(f"{name} document text.\n")
        ingest_file_via_path(client, name, str(path), api_key=key)


def _spy_routers(monkeypatch: pytest.MonkeyPatch) -> list[MultiCollectionRouter]:
    built: list[MultiCollectionRouter] = []
    real_build = route_service_module._build_router

    def recording(*args: Any, **kwargs: Any) -> MultiCollectionRouter:
        router = real_build(*args, **kwargs)
        built.append(router)
        return router

    monkeypatch.setattr(route_service_module, "_build_router", recording)
    return built


def _telemetry_entries(log_dir: str) -> list[dict[str, Any]]:
    lines = [
        line for path in Path(log_dir).glob("*.jsonl") for line in path.read_text().splitlines() if line.strip()
    ]
    return [entry for entry in map(json.loads, lines) if entry["endpoint"] == "route"]


def test_mcp_route_two_calls_in_two_namespaces_build_two_routers_and_each_answers_its_own_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S42: one lazily built service, one router per call, none kept on ``app.state``; each answer holds its own namespace."""
    key_a, key_b = secrets.token_hex(32), secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, namespaces={key_a: _NS_A, key_b: _NS_B}, mcp_enabled=True) as (
        client,
        _cfg,
        _admin_key,
    ):
        _ingest(client, key_a, tmp_path, "route_a_one", "route_a_two")
        _ingest(client, key_b, tmp_path, "route_b_one")
        client.app.state.config.routing_confidence_threshold = 0.0
        built = _spy_routers(monkeypatch)
        session_a, session_b = mcp_initialize(client, key_a), mcp_initialize(client, key_b)

        first = mcp_tool_call(client, key_a, session_a, "route", {"query": _QUERY})
        second = mcp_tool_call(client, key_b, session_b, "route", {"query": _QUERY})
        assert sorted(first["routable_names"]) == ["route_a_one", "route_a_two"]
        assert second["routable_names"] == ["route_b_one"]
        assert len(built) == 2
        assert built[0] is not built[1]

        with ThreadPoolExecutor(max_workers=2) as pool:
            future_a = pool.submit(mcp_tool_call, client, key_a, session_a, "route", {"query": _QUERY})
            future_b = pool.submit(mcp_tool_call, client, key_b, session_b, "route", {"query": _QUERY})
            concurrent_a, concurrent_b = future_a.result(), future_b.result()

        assert sorted(concurrent_a["routable_names"]) == ["route_a_one", "route_a_two"]
        assert concurrent_b["routable_names"] == ["route_b_one"]
        assert len(built) == 4
        assert len({id(router) for router in built}) == 4
        assert not any(isinstance(value, MultiCollectionRouter) for value in vars(client.app.state).values())


def test_mcp_route_records_one_route_entry_without_the_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S19: with telemetry on, one ``route`` entry per call, through the MCP tool, never the query."""
    with make_real_app(tmp_path, monkeypatch, telemetry_enabled=True, mcp_enabled=True) as (client, cfg, api_key):
        _ingest(client, api_key, tmp_path, "route_alpha")
        session = mcp_initialize(client, api_key)

        result = mcp_tool_call(client, api_key, session, "route", {"query": _QUERY})
        blank = mcp_tool_call(client, api_key, session, "route", {"query": "  "})

    assert "error" not in result
    assert blank == {"error": "query must not be empty", "code": "validation_error"}
    entries = _telemetry_entries(cfg.telemetry.log_dir)
    assert [entry["status"] for entry in entries] == ["ok", "validation_error"]
    assert entries[0]["collections"] == result["pinned_names"] + result["routable_names"]
    assert all(_QUERY not in json.dumps(entry) for entry in entries)


def test_mcp_route_a_writer_failure_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S22: a telemetry writer that raises never breaks the call."""
    with make_real_app(tmp_path, monkeypatch, telemetry_enabled=True, mcp_enabled=True) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path, "route_alpha")
        session = mcp_initialize(client, api_key)
        baseline = mcp_tool_call(client, api_key, session, "route", {"query": _QUERY})

        def _boom(_entry: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(client.app.state.telemetry_writer, "enqueue", _boom)
        result = mcp_tool_call(client, api_key, session, "route", {"query": _QUERY})

    assert result == baseline


def test_mcp_route_without_a_writer_answers_the_same_and_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S22: telemetry off, no writer, the same answer and no entry."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, cfg, api_key):
        _ingest(client, api_key, tmp_path, "route_alpha")
        session = mcp_initialize(client, api_key)

        result = mcp_tool_call(client, api_key, session, "route", {"query": _QUERY})

    assert "error" not in result
    assert not Path(cfg.telemetry.log_dir).exists() or _telemetry_entries(cfg.telemetry.log_dir) == []
