"""``collection list --json`` prints the REST body of ``GET /collections/``; its failures exit 1 on stderr."""
from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from _cli_server_stub import server_reported_stopped
from click.testing import CliRunner

from archon_search.cli.collection import collection
from tests.cli._collection_list import BAD_SHAPE_BODIES, BAD_SHAPE_MESSAGE, run_list


@pytest.mark.parametrize(
    "body",
    [
        [],
        [
            {"name": "zulu", "doc_count": 0, "searchable": False, "path": "/a\nb", "later_field": None},
            {"name": "alpha", "doc_count": 2, "searchable": True, "path": ""},
        ],
    ],
)
def test_listJson_printsRestArray(body: list) -> None:
    result = run_list(httpx.Response(200, json=body), "--json")

    assert result.exit_code == 0, result.output
    assert result.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(401),
            "Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.\n",
        ),
        (
            httpx.Response(503, json={"detail": "metadata store could not be reached", "code": "metadata_store_error"}),
            "Error: metadata store could not be reached",
        ),
        *((httpx.Response(200, json=body), BAD_SHAPE_MESSAGE) for body in BAD_SHAPE_BODIES.values()),
        (httpx.Response(200, text="null"), BAD_SHAPE_MESSAGE),
        (httpx.Response(200, text="<html>proxy</html>"), "unexpected response"),
    ],
    ids=["401", "503", *BAD_SHAPE_BODIES, "null", "not-json"],
)
def test_listJson_non200OrBadBody_exit1(response: httpx.Response, message: str) -> None:
    result = run_list(response, "--json")

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.stdout == ""
    assert message in result.stderr


@pytest.mark.parametrize("flags", [(), ("--json",)], ids=["text", "json"])
def test_list_unreachableServer_exit1(flags: tuple[str, ...]) -> None:
    with (
        server_reported_stopped(),
        patch("archon_search.cli.collection.httpx.get", side_effect=httpx.ConnectError("refused")),
    ):
        result = CliRunner().invoke(collection, ["list", *flags, "--api-key", "testkey"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "not running" in result.stderr.lower()
