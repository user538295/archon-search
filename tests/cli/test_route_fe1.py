"""FE-1 (interface-parity 04-ROUTE, S7, S8, S30, S31, S33, S35): the ``archon-search route`` command core.

The unit tests patch ``httpx.post`` of ``archon_search.cli.route`` and read the request the command builds; error
shapes are real ``httpx.Response`` objects of the shape the REST route sends.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import _error_message
from archon_search.cli.route import route
from archon_search.constants import CLI_ROUTE_REQUEST_TIMEOUT_SECONDS

_POST = "archon_search.cli.route.httpx.post"
_PROBE = "archon_search.cli._helpers.httpx.get"
_LOAD_KEY = "archon_search.cli._helpers.load_key"
_UNEXPECTED = "Error: server returned unexpected response"


def _body(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "pre_context": None,
        "pinned_names": [],
        "routable_names": ["docs"],
        "decomposer_invoked": False,
    }
    return {**base, **extra}


def _ok(payload: Any = None) -> httpx.Response:
    return httpx.Response(200, json=_body() if payload is None else payload)


def _run(args: list[str], resp: httpx.Response | None = None):
    with patch(_POST, return_value=resp or _ok()) as post:
        result = CliRunner().invoke(route, [*args, "--api-key", "k"])
    return result, post


def test_route_sends_slots_only_when_given() -> None:
    _, bare = _run(["q"])
    _, three = _run(["q", "--slots", "3"])
    _, zero = _run(["q", "--slots", "0"])

    assert bare.call_args.kwargs["json"] == {"query": "q"}
    assert three.call_args.kwargs["json"] == {"query": "q", "slots": 3}
    assert zero.call_args.kwargs["json"] == {"query": "q", "slots": 0}


def test_route_request_goes_to_route_with_bearer_key_and_the_cli_timeout_constant() -> None:
    with patch(_POST, return_value=_ok()) as post:
        result = CliRunner().invoke(route, ["q", "--api-url", "http://example.test:9/", "--api-key", "secret"])

    assert result.exit_code == 0, result.output
    assert post.call_args.args[0] == "http://example.test:9/route"
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer secret"}
    assert post.call_args.kwargs["timeout"] == CLI_ROUTE_REQUEST_TIMEOUT_SECONDS


def test_route_json_prints_the_rest_body_sorted_with_clean_stderr() -> None:
    payload = _body(pinned_names="not a list", routable_names=7, zeta=1, alpha=2)

    result, _ = _run(["q", "--json"], _ok(payload))

    assert result.exit_code == 0, result.output
    assert result.stdout == json.dumps(payload, indent=2, sort_keys=True) + "\n"
    assert result.stderr == ""


def _answer(status: int, *, json: Any = None, text: str | None = None):
    if text is not None:
        return httpx.Response(status, text=text, headers={"content-type": "text/plain"})
    if json is not None:
        return httpx.Response(status, json=json)
    return httpx.Response(status)


@pytest.mark.parametrize(
    ("resp", "expected"),
    [
        (_answer(400, json={"detail": "query must not be empty"}), "Error: query must not be empty\n"),
        (_answer(400, json={"detail": "slots must be >= 1"}), "Error: slots must be >= 1\n"),
        (
            _answer(422, json={"detail": [{"loc": ["body", "query"], "msg": "Field required"}]}),
            "Error: query: Field required\n",
        ),
        (_answer(504, json={"detail": "routing timed out"}), "Error: routing timed out\nThe server may still be loading models. Run again.\n"),
        (_answer(500, json={"detail": "route failed"}), "Error: route failed\n"),
        (_answer(500, text="Internal Server Error"), "Error: Internal Server Error\n"),
        (_answer(401), None),
    ],
)
def test_route_prints_a_clear_error_for_every_rest_shape(resp: httpx.Response, expected: str | None) -> None:
    result, _ = _run(["q"], resp)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (expected if expected is not None else _error_message(resp) + "\n")
    if expected is None:
        assert "API key" in result.stderr


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["human", "json"])
@pytest.mark.parametrize(
    "resp",
    [httpx.Response(200, json=["x"]), httpx.Response(200, text="not json")],
    ids=["not-an-object", "not-json"],
)
def test_route_a_200_that_is_not_a_json_object_exits_1_in_both_modes(
    flags: list[str], resp: httpx.Response
) -> None:
    result, _ = _run(["q", *flags], resp)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith(_UNEXPECTED)


def test_route_connection_refused_and_missing_key_print_the_shared_messages_and_exit_1() -> None:
    with patch(_PROBE, side_effect=httpx.ConnectError("refused")), patch(
        _POST, side_effect=httpx.ConnectError("refused")
    ):
        refused = CliRunner().invoke(route, ["q", "--api-key", "k", "--api-url", "http://h:1"])
    with patch(_LOAD_KEY, return_value=None), patch(_POST) as post:
        no_key = CliRunner().invoke(route, ["q"])

    assert refused.exit_code == 1
    assert refused.stderr == "archon-search serve is not running. Start it first with: archon-search serve\n"
    assert no_key.exit_code == 1
    assert "No API key found. Pass --api-key" in no_key.stderr
    post.assert_not_called()


def test_route_non_integer_slots_is_a_usage_error_exit_2() -> None:
    result, post = _run(["q", "--slots", "many"])

    assert result.exit_code == 2
    post.assert_not_called()
