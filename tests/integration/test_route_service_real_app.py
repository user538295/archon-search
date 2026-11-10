"""``RouteService.route`` on the real app: real store, real pipeline, stubbed embedder.

Run with:
    uv run pytest tests/integration/test_route_service_real_app.py --no-cov
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.router import MultiCollectionRouter
from archon_search.services import route_service as route_service_module
from archon_search.services.authz import AuthIdentity
from archon_search.services.container import build_route_service_from_state
from archon_search.services.route_command import RouteCommand
from archon_search.services.route_service import RouteOutcome, RouteService
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_CALLER = AuthIdentity(namespace=DEFAULT_NAMESPACE, admin=True)
_OTHER_CALLER = AuthIdentity(namespace="another-tenant", admin=True)
_QUERY = "payments and shipping"
_SLOTS = 2
_DESCRIPTION_WEIGHT = 0.4
_COLLECTIONS = ("route_alpha", "route_beta", "route_gamma")


def _ingest_all(client: Any, api_key: str, tmp_path: Path) -> None:
    for name in _COLLECTIONS:
        path = tmp_path / f"{name}.txt"
        path.write_text(f"{name} document text.\n")
        ingest_file_via_path(client, name, str(path), api_key=api_key)


def _run(client: Any, caller: AuthIdentity = _CALLER, **fields: Any) -> RouteOutcome:
    service = build_route_service_from_state(client.app.state)
    return client.portal.call(service.route, RouteCommand(query=_QUERY, **fields), caller)


def _spy_routers(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple[Any, ...], dict[str, Any], MultiCollectionRouter]]:
    built: list[tuple[tuple[Any, ...], dict[str, Any], MultiCollectionRouter]] = []
    real_build = route_service_module._build_router

    def recording(*args: Any, **kwargs: Any) -> MultiCollectionRouter:
        router = real_build(*args, **kwargs)
        built.append((args, kwargs, router))
        return router

    monkeypatch.setattr(route_service_module, "_build_router", recording)
    return built


def test_route_service_real_app_pinned_namespace_hybrid_and_two_routers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S9-S12, S23: pinned names stay in the namespace and out of the routable names; hybrid reaches the router; one seeded router per call."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest_all(client, api_key, tmp_path)
        config = client.app.state.config
        config.routing_confidence_threshold = 0.0
        config.routing_strategy = "hybrid"
        config.routing_description_weight = _DESCRIPTION_WEIGHT
        config.pinned_collections = ["/data/route_gamma", "/data/not-a-collection", "/data/route_alpha"]
        built = _spy_routers(monkeypatch)

        first = _run(client)
        second = _run(client, slots=_SLOTS)

        assert first.pinned_names == ["route_gamma", "route_alpha"]
        assert second.pinned_names == first.pinned_names
        assert first.routable_names == ["route_beta"]
        assert first.pre_context is None
        assert first.decomposer_invoked is False

        assert len(built) == 2
        assert built[0][2] is not built[1][2]
        for args, kwargs, router in built:
            assert args[0] is config
            assert kwargs["embedder"] is client.app.state.pipeline.global_embedder
            assert sorted(meta.name for meta in kwargs["initial_metadata"]) == sorted(_COLLECTIONS)
            assert router._strategy == "hybrid"
            assert router._description_weight == _DESCRIPTION_WEIGHT
        assert [args[1] for args, _kwargs, _router in built] == [config.routing_shortlist_size, _SLOTS]


def test_route_service_real_app_other_namespace_sees_nothing_and_makes_no_self_http_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S9, S23: an empty namespace seeds an empty list, so the router never fetches metadata over HTTP."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest_all(client, api_key, tmp_path)
        config = client.app.state.config
        config.pinned_collections = ["/data/route_alpha"]
        built = _spy_routers(monkeypatch)

        outcome = _run(client, caller=_OTHER_CALLER)

        assert outcome == RouteOutcome(pre_context=None, pinned_names=[], routable_names=[], decomposer_invoked=False)
        assert built[0][1]["initial_metadata"] == []
        assert built[0][2]._cached_metadata == []


def test_route_service_real_app_more_than_three_collections_builds_the_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3, S4: more than three routable collections give a block and the decomposer flag; the names are the namespace's."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        extra = ("route_delta", "route_epsilon")
        _ingest_all(client, api_key, tmp_path)
        for name in extra:
            path = tmp_path / f"{name}.txt"
            path.write_text(f"{name} document text.\n")
            ingest_file_via_path(client, name, str(path), api_key=api_key)
        client.app.state.config.routing_confidence_threshold = 0.0

        outcome = _run(client)

        assert outcome.pre_context is not None
        assert outcome.pre_context.startswith("<search_collections>")
        assert outcome.decomposer_invoked is True
        assert sorted(outcome.routable_names) == sorted((*_COLLECTIONS, *extra))
        assert isinstance(build_route_service_from_state(client.app.state), RouteService)


def test_route_service_real_app_writes_one_jsonl_entry_without_the_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S19: with telemetry on, one ``route`` entry per call: pinned then routable names, never the query."""
    with make_real_app(tmp_path, monkeypatch, telemetry_enabled=True) as (client, cfg, api_key):
        _ingest_all(client, api_key, tmp_path)
        outcome = _run(client)

    lines = [
        line for path in Path(cfg.telemetry.log_dir).glob("*.jsonl") for line in path.read_text().splitlines() if line.strip()
    ]
    entries = [json.loads(line) for line in lines if json.loads(line)["endpoint"] == "route"]
    (entry,) = entries
    assert entry["status"] == "ok"
    assert entry["collections"] == outcome.pinned_names + outcome.routable_names
    assert entry["decomposer_invoked"] is outcome.decomposer_invoked
    assert all(_QUERY not in line for line in lines)
