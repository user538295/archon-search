"""``archon-search collection info --json``: the REST body as the only stdout (roadmap S9, C5)."""
from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner, Result

from archon_search.cli.collection import collection

_BODY = {"name": "docs", "namespace": "default", "description": "line\none", "doc_count": 3, "last_indexed": None}


def _info_json(response: httpx.Response) -> Result:
    with patch("archon_search.cli.collection.httpx.get", return_value=response):
        return CliRunner().invoke(collection, ["info", "docs", "--api-key", "testkey", "--json"])


def test_infoJson_printsRestBody() -> None:
    result = _info_json(httpx.Response(200, json=_BODY))

    assert (result.exit_code, result.stderr) == (0, ""), result.output
    assert result.stdout == json.dumps(_BODY, indent=2, sort_keys=True) + "\n"


@pytest.mark.parametrize(
    ("response", "expected_error"),
    [
        (httpx.Response(401), "Error: the server rejected the API key."),
        (httpx.Response(404, json={"detail": "Collection not found"}), "Collection 'docs' not found."),
        (httpx.Response(503, json={"detail": "service unavailable"}), "Error: service unavailable"),
        (httpx.Response(200, json=["docs"]), "expected a JSON object"),
    ],
    ids=["401", "404", "503", "non-object"],
)
def test_infoJson_failure_stderrExit1(response: httpx.Response, expected_error: str) -> None:
    result = _info_json(response)

    assert (result.exit_code, result.stdout) == (1, ""), result.output
    assert expected_error in result.stderr
