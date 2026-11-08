"""FE-4 (interface-parity 02-SWC, S1, S6, S13, S16, S34, S36, S40): ``archon-search search-with-context`` against the real app.

The real app (real store and pipeline, a multi-chunk document) is reached through ``cli_against_app``, so the printed text
and ``--json`` output are what the REST adapter and the service answer, with no port bound.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.main import main
from archon_search.constants import DEFAULT_CONTEXT_WINDOW_MAX
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_COLLECTION = "swc-cli-docs"
_ROUTE = "/search-with-context"
_PARAGRAPHS = 12
_WORDS_PER_PARAGRAPH = 450
_QUERY = "keyword0 keyword5 keyword9"
_TOP_K = 3
_WINDOW = 2
_CHUNK_INDEX_SEPARATOR = "-"
_WRONG_KEY = "ab" * 32  # a well-formed key the server does not know
_BARE_401_TEXT = "the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file."


def _seed(client: TestClient, api_key: str, tmp_path: Path) -> None:
    paragraphs = [
        " ".join(f"keyword{index} word{n}" for n in range(_WORDS_PER_PARAGRAPH // 2)) for index in range(_PARAGRAPHS)
    ]
    path = tmp_path / "doc.txt"
    path.write_text("\n\n".join(paragraphs), encoding="utf-8")
    ingest_file_via_path(client, _COLLECTION, str(path), api_key=api_key)


def _rest(client: TestClient, api_key: str, **body: Any) -> Any:
    return client.post(
        _ROUTE,
        json={"collection": _COLLECTION, "query": _QUERY, **body},
        headers={"Authorization": f"Bearer {api_key}"},
    )


def _chunk_index(chunk: dict[str, Any]) -> int:
    return int(chunk["chunk_id"].split(_CHUNK_INDEX_SEPARATOR)[-1])


def _invoke(cli: Any, *args: str) -> Any:
    return cli.invoke(main, ["search-with-context", _QUERY, "--collection", _COLLECTION, *args])


def test_cli_swc_json_equals_the_rest_body_for_the_same_query_window_and_top_k(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _seed(client, api_key, tmp_path)
        rest = _rest(client, api_key, context_window=_WINDOW, top_k=_TOP_K)
        assert rest.status_code == 200, rest.text
        expected = rest.json()
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = _invoke(cli, "--context-window", str(_WINDOW), "--top-k", str(_TOP_K), "--json")

    assert run.exit_code == 0, run.output
    assert run.stdout == json.dumps(expected, indent=2, sort_keys=True) + "\n"
    assert len(expected["results"]) == _TOP_K
    assert max(len(item["context_before"]) for item in expected["results"]) == _WINDOW
    assert any(item["context_before"] or item["context_after"] for item in expected["results"])


def test_cli_swc_flat_filters_and_flags_map_to_the_nested_rest_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flat = ("--file-type", ".TXT", "--indexed-after", "2020-01-02", "--include-metadata", "--acl-context", "--top-k", "1")
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _seed(client, api_key, tmp_path)
        rest = _rest(
            client,
            api_key,
            filters={"file_type": ".TXT", "indexed_after": "2020-01-02"},
            include_metadata=True,
            acl_context=True,
            top_k=1,
        )
        assert rest.status_code == 200, rest.text
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = _invoke(cli, *flat, "--json")
            no_neighbours = _invoke(cli, "--context-window", "0", "--json")

    assert run.exit_code == 0, run.output
    assert json.loads(run.stdout) == rest.json()
    assert rest.json()["applied_filters"]["file_type"] == "txt"
    assert no_neighbours.exit_code == 0, no_neighbours.output
    assert all(
        not item["context_before"] and not item["context_after"] for item in json.loads(no_neighbours.stdout)["results"]
    )


def test_cli_swc_human_mode_prints_each_hit_with_the_rest_neighbours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _seed(client, api_key, tmp_path)
        expected = _rest(client, api_key, context_window=_WINDOW, top_k=_TOP_K).json()["results"]
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = _invoke(cli, "--context-window", str(_WINDOW), "--top-k", str(_TOP_K))

    assert run.exit_code == 0, run.output
    lines = run.stdout.splitlines()
    assert len(lines) == sum(1 + len(item["context_before"]) + len(item["context_after"]) for item in expected)
    assert [line for line in lines if line.startswith(("    before: ", "    after: "))] == [
        line for line in lines if line.startswith("    ")
    ]
    assert sum(line.startswith("    before: ") for line in lines) == sum(len(item["context_before"]) for item in expected)
    assert sum(line.startswith("    after: ") for line in lines) == sum(len(item["context_after"]) for item in expected)
    for rank, line in enumerate((ln for ln in lines if not ln.startswith("    ")), start=1):
        assert line.startswith(f"{rank}.  ")


def test_cli_swc_top_k_returns_exactly_n_hits_with_neighbours(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _seed(client, api_key, tmp_path)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = _invoke(cli, "--top-k", str(_TOP_K), "--json")

    assert run.exit_code == 0, run.output
    results = json.loads(run.stdout)["results"]
    assert len(results) == _TOP_K
    assert any(item["context_before"] or item["context_after"] for item in results)
    for item in results:
        centre = _chunk_index(item["result"])
        neighbours = (*item["context_before"], *item["context_after"])
        assert all(chunk["doc_id"] == item["result"]["doc_id"] for chunk in neighbours)
        assert all(_chunk_index(c) < centre for c in item["context_before"])
        assert all(_chunk_index(c) > centre for c in item["context_after"])


def test_cli_swc_window_above_the_cap_prints_the_422_text_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _seed(client, api_key, tmp_path)
        rest = _rest(client, api_key, context_window=DEFAULT_CONTEXT_WINDOW_MAX + 1)
        assert rest.status_code == 422
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = _invoke(cli, "--context-window", str(DEFAULT_CONTEXT_WINDOW_MAX + 1))

    assert run.exit_code == 1 and run.stdout == ""
    assert f"Error: {rest.json()['detail']}\n" in run.stderr


def test_cli_swc_unknown_collection_prints_the_404_text_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        rest = client.post(
            _ROUTE, json={"collection": "swc-missing", "query": _QUERY}, headers={"Authorization": f"Bearer {api_key}"}
        )
        assert rest.status_code == 404
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["search-with-context", _QUERY, "--collection", "swc-missing"])

    assert run.exit_code == 1 and run.stdout == ""
    assert f"Error: {rest.json()['detail']}\n" in run.stderr


def test_cli_swc_wrong_key_prints_the_401_text_and_exits_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        make_real_app(tmp_path, monkeypatch) as (client, _cfg, _api_key),
        cli_against_app(client, _WRONG_KEY, monkeypatch) as cli,
    ):
        run = _invoke(cli)

    assert run.exit_code == 1 and run.stdout == ""
    assert f"Error: {_BARE_401_TEXT}\n" in run.stderr
