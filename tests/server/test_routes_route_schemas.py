"""Unit tests for ``render_route_outcome`` (C9): the one render from the route outcome to the response."""
from __future__ import annotations

from archon_search.server.schemas import RouteResponse, render_route_outcome
from archon_search.services.route_service import RouteOutcome


def test_render_maps_all_four_outcome_fields_to_the_response() -> None:
    outcome = RouteOutcome(
        pre_context="<search_collections>a</search_collections>",
        pinned_names=["pinned"],
        routable_names=["a", "b"],
        decomposer_invoked=True,
    )

    response = render_route_outcome(outcome)

    assert isinstance(response, RouteResponse)
    assert response.pre_context == "<search_collections>a</search_collections>"
    assert response.pinned_names == ["pinned"]
    assert response.routable_names == ["a", "b"]
    assert response.decomposer_invoked is True


def test_render_keeps_a_null_pre_context_and_adds_no_other_field() -> None:
    outcome = RouteOutcome(pre_context=None, pinned_names=[], routable_names=["a"], decomposer_invoked=False)

    response = render_route_outcome(outcome)

    assert response.model_dump() == {
        "pre_context": None,
        "pinned_names": [],
        "routable_names": ["a"],
        "decomposer_invoked": False,
    }
