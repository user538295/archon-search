"""FE-1 (interface-parity 12-DOCS, S2, S30, S34, S41): ``document expiring`` against the real app."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from archon_search.cli.document import document
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import make_real_app
from tests.integration.test_list_documents_e2e import _at, _expiring, _seed
from tests.integration.test_rest_expiring_documents import _get

pytestmark = pytest.mark.integration

_NEXT_PAGE = "Next page: --cursor "


def test_documentExpiring_againstTheApp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = ["/c/a b.md", "/c/é 文.md", "/c/" + "deep-folder/" * 30 + "z.md"]
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        # Dated past the default 24 hours: a follow-up that lost the window would show nothing.
        _seed(client, "docs", [chunk for hours, path in enumerate(paths, 30) for chunk in _expiring(path, 1, _at(hours=hours))])
        sent: list[str] = []
        # The raw path: a decoded one cannot tell "%2E%2E" from a dot segment that httpx would drop.
        client.event_hooks["request"].append(lambda request: sent.append(request.url.raw_path.decode().split("?")[0]))
        with cli_against_app(client, key, monkeypatch) as cli:
            listed: list[str] = []
            window_args = ["--within-hours", "72"]
            for _ in paths:
                result = cli.invoke(document, ["expiring", "docs", "--limit", "1", *window_args])
                assert result.exit_code == 0, result.output
                lines = result.output.splitlines()
                assert "Showing 1 of 3 files overdue or expiring within 72h." in lines
                listed += [path for path in paths if any(line.endswith(path) for line in lines)]
                hints = [line.removeprefix(_NEXT_PAGE) for line in lines if line.startswith(_NEXT_PAGE)]
                if not hints:
                    break
                assert re.fullmatch(r"[A-Za-z0-9._-]+", hints[0])
                window_args = ["--cursor", hints[0]]

            as_json = cli.invoke(document, ["expiring", "docs", "--within-hours", "72", "--limit", "2", "--json"])
            rest = _get(client, key, "docs", within_hours=72, limit=2)
            marker = json.loads(as_json.stdout)["next_cursor"]
            same = cli.invoke(document, ["expiring", "docs", "--within-hours", "72", "--cursor", marker])
            other = cli.invoke(document, ["expiring", "docs", "--within-hours", "24", "--cursor", marker])
            sent.clear()
            refused = {
                name: cli.invoke(document, ["expiring", name, "--within-hours", "72"])
                for name in ("docs?within_hours=72", "docs#x", ".", "..")
            }

    assert listed == paths
    assert not hints
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.stdout) == rest.json()
    assert same.exit_code == 0, same.output
    assert "Showing 1 of 3 files overdue or expiring within 72h." in same.output.splitlines()
    assert (other.exit_code, other.stdout, other.stderr) == (
        1,
        "",
        "Error: within_hours differs from the window of the cursor; omit it or restart the listing without a cursor\n",
    )
    assert sent == [
        f"/collections/{segment}/expiring" for segment in ("docs%3Fwithin_hours%3D72", "docs%23x", "%2E", "%2E%2E")
    ]
    for name, result in refused.items():
        assert (result.exit_code, result.stdout, result.stderr) == (1, "", f"Collection '{name}' not found.\n")
