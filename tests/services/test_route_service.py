"""``RouteService.route`` (unit): the four-field outcome for each router answer, pinned names, one seeded router per call,
the routing limit and the mapping of every failure to the two route kinds.  Telemetry and stage timings come with their own task."""
from __future__ import annotations

import asyncio
import errno
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.constants import ROUTING_TIMEOUT_SECONDS
from archon_search.embedder import Embedder
from archon_search.router import MultiCollectionRouter
from archon_search.services import route_service as route_service_module
from archon_search.services.authz import AuthIdentity
from archon_search.services.route_command import RouteCommand
from archon_search.services.route_service import (
    RouteOutcome,
    RouteService,
    _build_router,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

_NAMESPACE = "tenant"
_CALLER = AuthIdentity(namespace=_NAMESPACE, admin=False)
_QUERY = "what is the refund policy"
_BLOCK = "<search_collections>\n- a: text\n</search_collections>"
_DEFAULT_SHORTLIST = 8
_SLOTS = 2
_DESCRIPTION_WEIGHT = 0.4
_THRESHOLD = 0.55


def _meta(*names: str) -> list[CollectionMeta]:
    return [CollectionMeta(name=name, namespace=_NAMESPACE) for name in names]


def _pipeline(meta: list[CollectionMeta] | None = None) -> MagicMock:
    pipeline = MagicMock()
    pipeline.get_all_collections_meta = AsyncMock(return_value=meta if meta is not None else _meta("a", "b"))
    return pipeline


def _fake_router(
    *, pre_context: str | None = None, routable: list[str] | None = None, decomposer: bool = False
) -> MagicMock:
    fake = MagicMock()
    fake.get_pre_context = AsyncMock(return_value=pre_context)
    fake.last_routable_names = routable if routable is not None else []
    fake.decomposer_was_invoked = decomposer
    return fake


def _route(
    pipeline: MagicMock, config: SearchConfig | None = None, command: RouteCommand | None = None
) -> RouteOutcome:
    service = RouteService(pipeline, config if config is not None else SearchConfig())
    return asyncio.run(service.route(command if command is not None else RouteCommand(query=_QUERY), _CALLER))


def _patched_router(fake: MagicMock) -> Any:
    return patch.object(route_service_module, "_build_router", return_value=fake)


@pytest.mark.parametrize(
    ("fake", "expected"),
    [
        pytest.param(
            _fake_router(routable=["a", "b"]),
            RouteOutcome(pre_context=None, pinned_names=[], routable_names=["a", "b"], decomposer_invoked=False),
            id="few-collections-null-block-names-filled",
        ),
        pytest.param(
            _fake_router(),
            RouteOutcome(pre_context=None, pinned_names=[], routable_names=[], decomposer_invoked=False),
            id="none-or-below-the-gate",
        ),
        pytest.param(
            _fake_router(pre_context=_BLOCK, routable=["a", "b", "c", "d"], decomposer=True),
            RouteOutcome(
                pre_context=_BLOCK, pinned_names=[], routable_names=["a", "b", "c", "d"], decomposer_invoked=True
            ),
            id="more-than-three-block-and-flag",
        ),
    ],
)
def test_route_service_returns_the_four_field_outcome_for_each_router_answer(
    fake: MagicMock, expected: RouteOutcome
) -> None:
    with _patched_router(fake):
        assert _route(_pipeline()) == expected


def test_route_service_cuts_routable_names_with_slots_and_passes_them_as_available_slots() -> None:
    fake = _fake_router(pre_context=_BLOCK, routable=["a", "b"], decomposer=True)
    with _patched_router(fake) as build:
        outcome = _route(_pipeline(), command=RouteCommand(query=_QUERY, slots=_SLOTS))
    assert outcome.routable_names == ["a", "b"]
    assert build.call_args.args[1] == _SLOTS
    fake.get_pre_context.assert_awaited_once_with(query=_QUERY, pinned_names=[], available_slots=_SLOTS)


def test_route_service_uses_the_configured_shortlist_when_slots_is_omitted() -> None:
    fake = _fake_router()
    with _patched_router(fake) as build:
        _route(_pipeline())
    assert build.call_args.args[1] == _DEFAULT_SHORTLIST
    assert fake.get_pre_context.await_args.kwargs["available_slots"] == _DEFAULT_SHORTLIST


def test_route_service_returns_a_copy_of_the_routable_names() -> None:
    fake = _fake_router(routable=["a"])
    with _patched_router(fake):
        outcome = _route(_pipeline())
    fake.last_routable_names.append("later")
    assert outcome.routable_names == ["a"]


def test_route_service_pinned_names_follow_config_order_stay_in_the_namespace_and_are_never_scored(tmp_path) -> None:
    config = SearchConfig(
        pinned_collections=["/data/zeta", "/data/elsewhere", "/data/alpha"], db_path=str(tmp_path)
    )
    fake = _fake_router(routable=["beta"])
    pipeline = _pipeline(_meta("alpha", "beta", "zeta"))
    with _patched_router(fake) as build:
        outcome = _route(pipeline, config)
    assert outcome.pinned_names == ["zeta", "alpha"]
    pipeline.get_all_collections_meta.assert_awaited_once_with(_NAMESPACE)
    assert fake.get_pre_context.await_args.kwargs["pinned_names"] == ["zeta", "alpha"]
    assert [meta.name for meta in build.call_args.kwargs["initial_metadata"]] == ["alpha", "beta", "zeta"]


def test_route_service_all_pinned_gives_empty_routable_names(tmp_path) -> None:
    config = SearchConfig(pinned_collections=["/data/alpha"], db_path=str(tmp_path))
    fake = _fake_router()
    with _patched_router(fake):
        outcome = _route(_pipeline(_meta("alpha")), config)
    assert outcome == RouteOutcome(pre_context=None, pinned_names=["alpha"], routable_names=[], decomposer_invoked=False)


def test_route_service_passes_strategy_weight_threshold_and_shortlist_size_to_one_seeded_router_per_call() -> None:
    config = SearchConfig(
        routing_strategy="hybrid", routing_description_weight=_DESCRIPTION_WEIGHT, routing_confidence_threshold=_THRESHOLD
    )
    pipeline = _pipeline(_meta("a"))
    pipeline.global_embedder.embed_one = AsyncMock(return_value=[0.0])
    service = RouteService(pipeline, config)
    built: list[MultiCollectionRouter] = []
    real_build = _build_router

    def recording_build(*args: Any, **kwargs: Any) -> MultiCollectionRouter:
        built.append(real_build(*args, **kwargs))
        return built[-1]

    with patch.object(route_service_module, "_build_router", side_effect=recording_build) as build:
        asyncio.run(service.route(RouteCommand(query=_QUERY), _CALLER))
        asyncio.run(service.route(RouteCommand(query=_QUERY, slots=_SLOTS), _CALLER))
    assert build.call_count == 2
    assert built[0] is not built[1]
    for call in build.call_args_list:
        assert call.args[0] is config
        assert call.kwargs["embedder"] is pipeline.global_embedder
    assert [call.args[1] for call in build.call_args_list] == [_DEFAULT_SHORTLIST, _SLOTS]
    router = built[0]
    assert router._strategy == "hybrid"
    assert router._description_weight == _DESCRIPTION_WEIGHT
    assert router._confidence_threshold == _THRESHOLD


def test_build_router_default_weight_matches_constant() -> None:
    from archon_search.constants import DEFAULT_ROUTING_DESCRIPTION_WEIGHT

    embedder = MagicMock(spec=Embedder)
    router = _build_router(SearchConfig(), _DEFAULT_SHORTLIST, embedder=embedder, initial_metadata=[])
    assert router._description_weight == DEFAULT_ROUTING_DESCRIPTION_WEIGHT


def test_route_service_empty_namespace_seeds_an_empty_list() -> None:
    fake = _fake_router()
    with _patched_router(fake) as build:
        _route(_pipeline([]))
    assert build.call_args.kwargs["initial_metadata"] == []


def test_route_service_reads_the_routing_limit_from_its_module_alias_at_call_time() -> None:
    fake = _fake_router()
    seen: list[float] = []
    real_wait_for = asyncio.wait_for

    async def recording_wait_for(awaitable: Any, timeout: float) -> Any:
        seen.append(timeout)
        return await real_wait_for(awaitable, timeout=timeout)

    with _patched_router(fake), patch.object(route_service_module.asyncio, "wait_for", recording_wait_for):
        _route(_pipeline())
        with patch.object(route_service_module, "_ROUTING_TIMEOUT_SECONDS", 7.0):
            _route(_pipeline())
    assert seen == [ROUTING_TIMEOUT_SECONDS, 7.0]


async def _never(*_: Any, **__: Any) -> None:
    await asyncio.sleep(10)


def test_route_service_maps_a_router_that_exceeds_the_limit_to_routing_timed_out() -> None:
    fake = _fake_router()
    fake.get_pre_context = _never
    with (
        _patched_router(fake),
        patch.object(route_service_module, "_ROUTING_TIMEOUT_SECONDS", 0.05),
        pytest.raises(ServiceError) as caught,
    ):
        _route(_pipeline())
    assert caught.value.kind is ServiceErrorKind.ROUTING_TIMED_OUT
    assert isinstance(caught.value.__cause__, TimeoutError)


def _failing_pipeline(error: BaseException) -> MagicMock:
    pipeline = _pipeline()
    pipeline.get_all_collections_meta = AsyncMock(side_effect=error)
    return pipeline


def _embedder_load_failure_pipeline() -> MagicMock:
    pipeline = _pipeline()
    type(pipeline).global_embedder = property(lambda _self: (_ for _ in ()).throw(OSError("weights missing")))
    return pipeline


@pytest.mark.parametrize(
    ("kind", "make_pipeline", "router_error"),
    [
        pytest.param(ServiceErrorKind.ROUTING_TIMED_OUT, lambda: _failing_pipeline(TimeoutError()), None, id="listing-timeout"),
        pytest.param(
            ServiceErrorKind.ROUTING_TIMED_OUT, lambda: _failing_pipeline(OSError(errno.ETIMEDOUT, "timed out")), None, id="store-etimedout"
        ),
        pytest.param(ServiceErrorKind.ROUTING_TIMED_OUT, _pipeline, TimeoutError(), id="router-timeout"),
        pytest.param(ServiceErrorKind.ROUTE_FAILED, lambda: _failing_pipeline(RuntimeError("lance")), None, id="listing-failure"),
        pytest.param(ServiceErrorKind.ROUTE_FAILED, _pipeline, RuntimeError("router"), id="router-failure"),
        pytest.param(ServiceErrorKind.ROUTE_FAILED, _embedder_load_failure_pipeline, None, id="embedder-load-failure"),
    ],
)
def test_route_service_maps_timeout_and_every_other_failure_to_the_two_kinds(
    kind: ServiceErrorKind, make_pipeline: Any, router_error: Exception | None
) -> None:
    fake = _fake_router()
    if router_error is not None:
        fake.get_pre_context = AsyncMock(side_effect=router_error)
    pipeline = make_pipeline()
    with _patched_router(fake), pytest.raises(ServiceError) as caught:
        _route(pipeline)
    assert caught.value.kind is kind
    assert caught.value.__cause__ is not None
    assert "lance" not in caught.value.detail


def test_route_service_a_router_build_failure_is_route_failed() -> None:
    with (
        patch.object(route_service_module, "_build_router", side_effect=RuntimeError("no model")),
        pytest.raises(ServiceError) as caught,
    ):
        _route(_pipeline())
    assert caught.value.kind is ServiceErrorKind.ROUTE_FAILED


def test_route_service_a_cancelled_run_is_not_swallowed() -> None:
    fake = _fake_router()
    fake.get_pre_context = AsyncMock(side_effect=asyncio.CancelledError())
    with _patched_router(fake), pytest.raises(asyncio.CancelledError):
        _route(_pipeline())


def test_route_service_a_blank_query_and_bad_slots_are_validation_errors_before_any_call() -> None:
    pipeline = _pipeline()
    with _patched_router(_fake_router()) as build:
        for command in (RouteCommand(query="  "), RouteCommand(query=_QUERY, slots=0)):
            with pytest.raises(ServiceError) as caught:
                _route(pipeline, command=command)
            assert caught.value.kind is ServiceErrorKind.VALIDATION
    pipeline.get_all_collections_meta.assert_not_called()
    build.assert_not_called()


def test_route_service_gives_the_router_the_query_unstripped() -> None:
    fake = _fake_router()
    with _patched_router(fake):
        _route(_pipeline(), command=RouteCommand(query=f"  {_QUERY} \n"))
    assert fake.get_pre_context.await_args.kwargs["query"] == f"  {_QUERY} \n"
