"""``archon-search collection update``: the request it sends and what it prints (roadmap S13, C5)."""
from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from _cli_server_stub import server_reported_stopped
from click.testing import CliRunner, Result

from archon_search.cli.collection import collection

_PATCH = "archon_search.cli.collection.httpx.patch"
_HINT = "Run 'archon-search collection reindex {}' to apply the new model."


def _detail(**changes: object) -> dict[str, object]:
    return {
        "name": "docs",
        "description": None,
        "namespace": "default",
        "path": "/data/docs",
        "status": "ready",
        "searchable": True,
        "doc_count": 1,
        "chunk_count": 2,
        "active_embedding_model": "model-a",
        "pending_embedding_model": None,
        "needs_reindex": False,
        "reindex_job_id": None,
        "last_indexed": None,
        "default_ttl_seconds": None,
        "schema_version": 0,
        "centroid_present": False,
    } | changes


def _invoke(*args: str, command: str = "update", name: str = "docs") -> Result:
    return CliRunner().invoke(collection, [command, name, *args, "--api-key", "test-key"])


@pytest.mark.parametrize(
    ("args", "body"),
    [
        pytest.param(["--model", "model-b"], {"embedding_model": "model-b"}, id="model"),
        pytest.param(["--model", ""], {"embedding_model": ""}, id="empty-model-is-sent"),
        pytest.param(["--default-ttl", "1"], {"default_ttl_seconds": 1}, id="ttl-min"),
        pytest.param(["--default-ttl", "2147483647"], {"default_ttl_seconds": 2147483647}, id="ttl-max"),
        pytest.param(["--no-default-ttl"], {"default_ttl_seconds": None}, id="ttl-removed"),
        pytest.param(
            ["--model", "model-b", "--no-default-ttl"],
            {"embedding_model": "model-b", "default_ttl_seconds": None},
            id="both",
        ),
    ],
)
def test_update_requestAndUsageErrors(args: list[str], body: dict[str, object]) -> None:
    with patch(_PATCH, return_value=httpx.Response(200, json=_detail())) as sent:
        result = _invoke(*args, "--api-url", "http://srv:1/", name="a?b")

    assert result.exit_code == 0, result.output
    sent.assert_called_once()
    assert sent.call_args.args == ("http://srv:1/collections/a%3Fb",)
    assert sent.call_args.kwargs["json"] == body
    assert sent.call_args.kwargs["headers"] == {"Authorization": "Bearer test-key"}


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="nothing-to-change"),
        pytest.param(["--default-ttl", "5", "--no-default-ttl"], id="both-ttl-flags"),
        pytest.param(["--default-ttl", "0"], id="below-range"),
        pytest.param(["--default-ttl", "2147483648"], id="above-range"),
    ],
)
def test_update_usageError_exit2WithoutRequest(args: list[str]) -> None:
    with (
        patch(_PATCH) as sent,
        patch("archon_search.cli.collection._resolve_api_key") as resolve_key,
    ):
        result = _invoke(*args)

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    sent.assert_not_called()
    resolve_key.assert_not_called()


def test_update_textJsonAndReindexHint() -> None:
    pending = _detail(pending_embedding_model="model-b", needs_reindex=True, default_ttl_seconds=60)
    answer = httpx.Response(200, json=pending)
    with patch(_PATCH, return_value=answer), patch("archon_search.cli.collection.httpx.get", return_value=answer):
        info = _invoke(command="info", name="my docs")
        with_model = _invoke("--model", "model-b", name="my docs")
        ttl_only = _invoke("--default-ttl", "60", name="my docs")
        as_json = _invoke("--model", "model-b", "--json", name="my docs")
    with patch(_PATCH, return_value=httpx.Response(200, json=_detail(active_embedding_model="model-b"))):
        switched = _invoke("--model", "model-b")

    assert "pending_embedding_model: model-b" in info.stdout.splitlines()
    assert ttl_only.stdout == info.stdout
    assert with_model.stdout == info.stdout + _HINT.format("'my docs'") + "\n"
    assert as_json.stdout == json.dumps(pending, indent=2, sort_keys=True) + "\n"
    assert "collection reindex" not in switched.stdout
    assert "active_embedding_model: model-b" in switched.stdout.splitlines()


@pytest.mark.parametrize(
    ("answer", "line"),
    [
        pytest.param(
            httpx.Response(401),
            "Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.",
            id="401",
        ),
        pytest.param(
            httpx.Response(404, json={"detail": "Collection 'docs' not found"}),
            "Collection 'docs' not found.",
            id="404",
        ),
        pytest.param(
            httpx.Response(409, json={"detail": "reindex in progress"}), "Error: reindex in progress", id="409"
        ),
        pytest.param(
            httpx.Response(422, json={"detail": "dimension\nmismatch\x1b[31m"}),
            "Error: dimension mismatch [31m",
            id="422-text",
        ),
        pytest.param(
            httpx.Response(
                422,
                json={"detail": [{"loc": ["body", "embedding_model"], "msg": "Value error, model must not be empty"}]},
            ),
            "Error: model must not be empty",
            id="422-list",
        ),
        pytest.param(
            httpx.Response(503, json={"detail": "busy", "code": "store_busy"}, headers={"Retry-After": "30"}),
            "Error: busy (retry after 30s)",
            id="503-retry-after",
        ),
        pytest.param(
            httpx.Response(200, json=["not", "an", "object"]),
            "Error: server returned unexpected response: expected a JSON object",
            id="wrong-shape",
        ),
    ],
)
def test_update_failures_oneCleanLine(answer: httpx.Response, line: str) -> None:
    with patch(_PATCH, return_value=answer):
        result = _invoke("--model", "model-b")

    assert (result.exit_code, result.stdout, result.stderr) == (1, "", line + "\n")


def test_update_connectFailure_oneCleanLine() -> None:
    with server_reported_stopped(), patch(_PATCH, side_effect=httpx.ConnectError("refused")):
        result = _invoke("--no-default-ttl")

    assert (result.exit_code, result.stdout) == (1, ""), result.output
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert "not running" in result.stderr
