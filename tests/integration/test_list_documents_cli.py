"""FE-1 (interface-parity 10-DOCS, S18): ``document list`` against the real app."""

from __future__ import annotations

import re

import pytest

from archon_search.cli.document import document
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import ingest_doc, make_real_app

pytestmark = pytest.mark.integration

_NEXT_PAGE = "Next page: --cursor "


def test_documentList_markerPastesBack(tmp_path, monkeypatch) -> None:
    paths = sorted(
        str(tmp_path / name)
        for name in ("a b.md", "it's \"q\" $(x) & y.md", "é ű 文.md", "long/" + "deep-folder/" * 30 + "z.md")
    )
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        for position, path in enumerate(paths):
            ingest_doc(client, "docs", f"text number {position}", path, api_key=api_key)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            listed: list[str] = []
            marker_args: list[str] = []
            for _ in paths:
                result = cli.invoke(document, ["list", "docs", "--limit", "1", *marker_args])
                assert result.exit_code == 0, result.output
                lines = result.output.splitlines()
                listed += [path for path in paths if any(line.endswith(path) for line in lines)]
                hints = [line.removeprefix(_NEXT_PAGE) for line in lines if line.startswith(_NEXT_PAGE)]
                if not hints:
                    break
                assert re.fullmatch(r"[A-Za-z0-9._-]+", hints[0])
                marker_args = ["--cursor", hints[0]]

    assert listed == paths
    assert not hints
