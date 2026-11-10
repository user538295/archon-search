"""The CLI route request timeout is the routing limit plus a named margin (C8)."""

from archon_search.constants import (
    CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS,
    CLI_ROUTE_REQUEST_TIMEOUT_SECONDS,
    ROUTING_TIMEOUT_SECONDS,
)


def test_route_timeout_is_30_plus_a_five_second_margin() -> None:
    assert ROUTING_TIMEOUT_SECONDS == 30.0
    assert CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS == 5.0
    assert CLI_ROUTE_REQUEST_TIMEOUT_SECONDS == ROUTING_TIMEOUT_SECONDS + CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS
    assert CLI_ROUTE_REQUEST_TIMEOUT_SECONDS == 35.0
    assert isinstance(CLI_ROUTE_REQUEST_TIMEOUT_SECONDS, float)
