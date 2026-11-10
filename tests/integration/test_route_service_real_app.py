"""``RouteService.route`` on the real app: real store, real pipeline, stubbed embedder.

Run with:
    uv run pytest tests/integration/test_route_service_real_app.py --no-cov
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.router import MultiCollectionRouter
from archon_search.services import route_service as route_service_module
from archon_search.services.authz import AuthIdentity
from archon_search.services.container import build_route_service_from_state
from archon_search.services.route_command import RouteCommand
from archon_search.services.route_service import RouteOutcome
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_CALLER = AuthIdentity(namespace=DEFAULT_NAMESPACE, admin=True)
_OTHER_CALLER = AuthIdentity(namespace="another-tenant", admin=True)
_QUERY = "payments and shipping"
_SLOTS = 2
_DESCRIPTION_WEIGHT = 0.4
_COLLECTIONS = ("route_alpha", "route_beta", "route_gamma")
_OTHER_TENANT_COLLECTIONS = 5
_OTHER_DESCRIPTION = "OTHER-TENANT-PRIVATE-DESCRIPTION"
_ROOMY_SLOTS = 10


def _seed_meta(client: Any, **fields: Any) -> None:
    """Write a meta-only collection row (all the route reads) into the app's store."""
    meta = CollectionMeta(**{"active_embedding_model": client.app.state.config.embedding_model, **fields})
    client.portal.call(client.app.state.search_store.update_collection_meta, meta)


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
    """S5: more than three routable collections give a block and the decomposer flag; the names are the namespace's."""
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


def test_route_service_real_app_two_populated_namespaces_never_leak_names_or_descriptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10: with more than three collections in each namespace, neither caller's names or descriptions reach the other."""
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        _ingest_all(client, api_key, tmp_path)
        path = tmp_path / "route_delta.txt"
        path.write_text("route_delta document text.\n")
        ingest_file_via_path(client, "route_delta", str(path), api_key=api_key)
        mine = {*_COLLECTIONS, "route_delta"}
        other = {f"tenant_b_{index}" for index in range(_OTHER_TENANT_COLLECTIONS)}
        for name in sorted(other):
            _seed_meta(client, name=name, namespace=_OTHER_CALLER.namespace, description=f"{_OTHER_DESCRIPTION} {name}")
        cfg.routing_confidence_threshold = 0.0
        cfg.pinned_collections = ["/data/tenant_b_0"]

        own = _run(client)
        theirs = _run(client, caller=_OTHER_CALLER)

        assert own.pre_context is not None
        assert theirs.pre_context is not None
        assert set(own.routable_names) == mine
        assert own.pinned_names == []
        assert set(theirs.routable_names) == other - {"tenant_b_0"}
        assert theirs.pinned_names == ["tenant_b_0"]
        assert not other & set(own.routable_names)
        assert _OTHER_DESCRIPTION not in own.pre_context
        assert not any(name in own.pre_context for name in other)
        assert not any(name in theirs.pre_context for name in mine)


def test_route_service_real_app_collections_without_a_usable_centroid_follow_the_scored_ones_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S11: a collection with no centroid or another embedding model is ranked after the scored ones, in name order."""
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        _ingest_all(client, api_key, tmp_path)
        # Names sort before and between the scored ones, so only the router's rule can put them last.
        _seed_meta(client, name="aaa_no_centroid", namespace=_CALLER.namespace)
        _seed_meta(
            client,
            name="bbb_other_model",
            namespace=_CALLER.namespace,
            centroid=[1.0],
            active_embedding_model="some-other-embedding-model",
        )
        cfg.routing_confidence_threshold = 0.0

        outcome = _run(client, slots=_ROOMY_SLOTS)

        assert outcome.routable_names == [*sorted(_COLLECTIONS), "aaa_no_centroid", "bbb_other_model"]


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
