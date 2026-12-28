"""``collection list`` against one canned answer, and the bodies both of its modes refuse."""
from __future__ import annotations

from unittest.mock import patch

import httpx
from click.testing import CliRunner, Result

from archon_search.cli.collection import collection

BAD_SHAPE_MESSAGE = "unexpected response: expected a JSON array of objects"
# Bodies of a 200 answer that are not an array of objects, by test id.
BAD_SHAPE_BODIES = {"object": {"name": "docs"}, "non-object-entry": [{"name": "docs"}, "docs"]}


def run_list(response: httpx.Response, *flags: str) -> Result:
    with patch("archon_search.cli.collection.httpx.get", return_value=response):
        return CliRunner().invoke(collection, ["list", *flags, "--api-key", "testkey"])
