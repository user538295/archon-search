"""FE-4 (interface-parity 04-ROUTE, S32): ``archon-search route`` gives up on a server that never answers.

The in-process test bridge cannot raise ``ReadTimeout``, so this runs the command against a real uvicorn socket whose
``POST /route`` is held longer than the request timeout, which is patched small (the real constant is 35 s).
"""

from __future__ import annotations

import asyncio

import pytest
from click.testing import CliRunner
from fastapi import FastAPI

from archon_search.cli.route import route
from tests._fake_model_server import keep_loopback_out_of_proxies
from tests._uvicorn_server import LOOPBACK, serving

pytestmark = pytest.mark.integration

_REQUEST_TIMEOUT_SECONDS = 0.3
_HOLD_SECONDS = 5.0
# The message is formatted from the (patched) timeout constant, not hard-coded.
_STOP = "No answer after 0.3 s. The server may still be loading models. Run again."


def _held_route_app() -> FastAPI:
    app = FastAPI()

    @app.post("/route")
    async def held() -> dict:
        await asyncio.sleep(_HOLD_SECONDS)
        return {}

    return app


def test_cli_route_read_timeout_over_a_real_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    keep_loopback_out_of_proxies(monkeypatch)
    monkeypatch.setattr("archon_search.cli.route.CLI_ROUTE_REQUEST_TIMEOUT_SECONDS", _REQUEST_TIMEOUT_SECONDS)

    with serving(_held_route_app()) as port:
        result = CliRunner().invoke(route, ["q", "--api-key", "k", "--api-url", f"http://{LOOPBACK}:{port}"])

    assert result.exit_code == 1
    assert result.stderr == _STOP + "\n"
