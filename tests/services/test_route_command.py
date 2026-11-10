"""BE-5: ``RouteCommand`` and its normaliser (C1; S6, S7, S8, S14)."""
from __future__ import annotations

import dataclasses

import pytest

from archon_search.services.route_command import (
    RouteCommand,
    check_route_query,
    check_route_slots,
    normalize_route_command,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

_QUERY_TEXT = "query must not be empty"
_SLOTS_TEXT = "slots must be >= 1"


def _validation_detail(call, *args) -> str:
    with pytest.raises(ServiceError) as excinfo:
        call(*args)
    assert excinfo.value.kind is ServiceErrorKind.VALIDATION
    return excinfo.value.detail


@pytest.mark.parametrize("query", ["", " ", "\t\n  "])
def test_route_normaliser_rejects_a_blank_query_before_bad_slots_with_rests_texts(query):
    assert _validation_detail(normalize_route_command, RouteCommand(query=query, slots=0)) == _QUERY_TEXT
    assert _validation_detail(normalize_route_command, RouteCommand(query=query)) == _QUERY_TEXT


@pytest.mark.parametrize("slots", [0, -1, -100])
def test_route_normaliser_rejects_slots_below_one_and_accepts_none_and_very_large(slots):
    assert _validation_detail(normalize_route_command, RouteCommand(query="q", slots=slots)) == _SLOTS_TEXT
    assert normalize_route_command(RouteCommand(query="q")).slots is None
    assert normalize_route_command(RouteCommand(query="q", slots=1)).slots == 1
    assert normalize_route_command(RouteCommand(query="q", slots=10**9)).slots == 10**9


def test_route_normaliser_returns_the_query_unstripped():
    command = RouteCommand(query="  hello world \n", slots=2)
    assert normalize_route_command(command) == command


def test_route_rule_checks_report_which_rule_failed():
    assert _validation_detail(check_route_query, "   ") == _QUERY_TEXT
    assert _validation_detail(check_route_slots, 0) == _SLOTS_TEXT
    check_route_query(" x ")
    check_route_slots(None)
    check_route_slots(5)


def test_route_command_is_frozen_with_slots_and_slots_default_none():
    command = RouteCommand(query="q")
    assert command.slots is None
    assert not hasattr(command, "__dict__")
    with pytest.raises(dataclasses.FrozenInstanceError):
        command.query = "other"  # type: ignore[misc]
