"""What MCP ingest refuses, and what each interface records, on a real server: a call without a collection writes nothing
(S18), a call over the ingest limit changes nothing (S30), and an added folder says which interface added it (S38).
REST, the CLI and MCP refuse an unsafe pattern or path (S10, S20), an oversized input (S23) and an invalid collection
name (S19) with the same text."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from archon_search._path_safety import MAX_GLOB_RECURSIVE_SEGMENTS
from archon_search.cli.main import main
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration._collection_helpers import make_folder, write_documents_file
from tests.integration.conftest import (
    hold_pipeline_write,
    make_real_app,
    mcp_headers,
    mcp_initialize,
    mcp_tool_call,
    search,
    serve_real_app,
)

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_POLL_SECONDS = 0.05
_ONE_SLOT = "[ingest]\nmax_concurrent_tasks = 1\n"
_NAMESPACE_TOKEN = "a" * 64
_NAMESPACE = "team"
_ONE_MB_LIMIT = "[ingest]\nmax_file_mb = 1\n"
# Wire texts, literal on purpose.
_TOO_LARGE_DETAIL = (
    "File size 2 MB exceeds the configured limit of 1 MB (`[ingest].max_file_mb`). "
    "Raise the limit in `archon-search.toml` or split the file."
)
_ROOTS_REQUIRED_DETAIL = (
    "path is unsafe: path-based ingest by this API key needs the operator to set [ingest].allowed_roots; "
    "send the content as inline documents instead"
)


def _ingest_arguments(tmp_path: Path) -> dict[str, dict[str, Any]]:
    """One valid call of each ingest tool, without its collection."""
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "inside.txt").write_text("folder text\n")
    return {
        "ingest_file": {"path": str(loose)},
        "ingest_directory": {"path": str(folder)},
        "ingest_documents": {"documents": [{"text": "prepared text", "source_path": str(tmp_path / "doc.md")}]},
    }


def test_e2e_mcpWithoutCollection_writesNothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _ingest_arguments(tmp_path)
    with (
        serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, cfg, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        auth = {"Authorization": f"Bearer {key}"}
        session = mcp_initialize(client, key)

        def stored() -> tuple[list[str], Any, Any]:
            """The tables on disk, the collections and the jobs: every place an ingest leaves a trace."""
            tables = sorted(path.name for path in Path(cfg.db_path).glob("*.lance"))
            collections = client.get("/collections/", headers=auth).json()
            return tables, collections, client.get("/jobs", headers=auth).json()["items"]

        before = stored()
        for tool, arguments in calls.items():
            response = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
                headers=mcp_headers(key, session),
            )
            data = [line[5:] for line in response.text.split("\n") if line.startswith("data:")]
            refused = json.loads(data[-1])["result"]
            assert refused["isError"] is True, tool
            error, argument, reason = refused["content"][0]["text"].splitlines()[:3]
            assert (error, argument) == (f"1 validation error for call[{tool}]", "collection"), tool
            assert reason.strip().startswith("Missing required argument [type=missing_argument, "), reason

        assert stored() == before


def test_e2e_mcpAtIngestLimit_busyNothingChanges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _ingest_arguments(tmp_path)
    with (
        serve_real_app(tmp_path, monkeypatch, toml_content=_ONE_SLOT, mcp_enabled=True) as (base_url, cfg, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as holder,
    ):
        auth = {"Authorization": f"Bearer {key}"}
        session = mcp_initialize(client, key)
        holder_session = mcp_initialize(holder, key)

        def call(tool: str) -> Any:
            return mcp_tool_call(client, key, session, tool, {"collection": "docs", **calls[tool]})

        def stored() -> tuple[list[str], Any, Any, Any]:
            tables = sorted(path.name for path in Path(cfg.db_path).glob("*.lance"))
            collections = client.get("/collections/", headers=auth).json()
            documents = client.get("/collections/docs/documents", headers=auth).json()
            return tables, collections, documents, client.get("/jobs", headers=auth).json()["items"]

        assert call("ingest_file")["status"] == "ok"  # something a refused call could replace or add to
        entered, release = hold_pipeline_write(monkeypatch, "ingest_documents")
        with ThreadPoolExecutor(max_workers=1) as pool:
            holding = pool.submit(
                mcp_tool_call, holder, key, holder_session, "ingest_documents",
                {"collection": "holder", **calls["ingest_documents"]},
            )
            try:
                assert entered.wait(_DEADLINE_SECONDS), "the holding ingest never reached the pipeline"
                (tmp_path / "loose.txt").write_text("changed text\n")
                before = stored()
                for tool in calls:
                    assert call(tool) == {
                        "error": "too many ingest jobs are running; retry later",
                        "code": "ingest_busy",
                    }, tool
                assert stored() == before
            finally:
                release.set()
            assert [r["status"] for r in holding.result(_DEADLINE_SECONDS)] == ["ok"]

        # With the slot free again the same calls do change the collection.
        assert call("ingest_file")["status"] == "ok"
        for tool in ("ingest_directory", "ingest_documents"):
            assert [r["status"] for r in call(tool)] == ["ok"], tool
        assert client.get("/collections/docs/documents", headers=auth).json()["total"] == len(calls)


def test_e2e_addCollection_recordsPerInterface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folders = {name: make_folder(tmp_path, name) for name in ("byrest", "bymcp", "bycli")}
    monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", _POLL_SECONDS)
    with (
        serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, _, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        auth = {"Authorization": f"Bearer {key}"}

        def wait_done(job_id: str) -> None:
            deadline = time.monotonic() + _DEADLINE_SECONDS
            while (job := client.get(f"/jobs/{job_id}", headers=auth).json())["status"] != "DONE":
                assert job["status"] in ("PENDING", "RUNNING") and time.monotonic() < deadline, job
                time.sleep(_POLL_SECONDS)

        response = client.post("/collections/", json={"path": folders["byrest"]}, headers=auth)
        assert response.status_code == 202, response.text
        wait_done(response.json()["job_id"])

        session = mcp_initialize(client, key)
        wait_done(mcp_tool_call(client, key, session, "add_collection", {"path": folders["bymcp"]})["job_id"])

        added = CliRunner().invoke(
            main, ["collection", "add", folders["bycli"], "--wait", "--api-url", base_url, "--api-key", key]
        )
        assert added.exit_code == 0, added.output

        recorded = {
            name: {item["ingested_by"] for item in search(client, name, "document text", api_key=key)}
            for name in folders
        }
        # REST without ``X-Ingested-By`` and the CLI record what they did before; only MCP is new.
        assert recorded == {"byrest": {"http"}, "bymcp": {"mcp"}, "bycli": {"cli"}}


class _ThreeInterfaces:
    """One request sent over REST, the CLI and MCP with one key, answering what each refused it with."""

    def __init__(self, client: TestClient, cli: CliBridge, key: str, tmp_path: Path) -> None:
        self._client = client
        self._cli = cli
        self._key = key
        self._tmp_path = tmp_path
        self._session = mcp_initialize(client, key)

    def refusals(self, tool: str, source: dict[str, Any], collection: str = "refused") -> tuple[str, str, str]:
        """``(REST detail, CLI error text, MCP error)`` of *source* (``path``/``glob_pattern`` or ``documents``)."""
        headers = {"Authorization": f"Bearer {self._key}"}
        response = self._client.post("/ingest", json={"collection": collection, **source}, headers=headers)
        assert 400 <= response.status_code < 500, response.text

        if "documents" in source:
            args = ["--documents", write_documents_file(self._tmp_path, source["documents"])]
        else:
            args = ["--path", source["path"]]
            if "glob_pattern" in source:
                args += ["--glob-pattern", source["glob_pattern"]]
        run = self._cli.invoke(main, ["ingest", *args, "--collection", collection], token=self._key)
        assert run.exit_code == 1, run.output
        assert run.stderr.startswith("Error: "), run.stderr

        answer = mcp_tool_call(
            self._client, self._key, self._session, tool, {"collection": collection, **source}
        )
        detail = response.json()["detail"]
        # ``file_too_large`` answers a coded object; its message is the text the other interfaces show.
        if isinstance(detail, dict):
            detail = detail["message"]
        return detail, run.stderr.removeprefix("Error: ").strip(), answer["error"]


def _nothing_stored(client: TestClient, keys: tuple[str, ...], cfg: Any) -> None:
    """No job, collection or table; each of *keys* is asked, as a key sees only its own namespace's rows."""
    for key in keys:
        headers = {"Authorization": f"Bearer {key}"}
        assert client.get("/jobs", headers=headers).json()["items"] == []
        assert client.get("/collections/", headers=headers).json() == []
    assert list(Path(cfg.db_path).glob("*.lance")) == []


def test_e2e_unsafePatternAndPath_sameTextOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S10, S20: the same pattern and path rules, with the same text, for an admin and a non-admin key."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (allowed / "inside.md").write_text("inside text\n")
    (allowed / "id_rsa").write_text("not really a key\n")
    (allowed / "link.md").symlink_to(allowed / "inside.md")
    outside = tmp_path / "outside.md"
    outside.write_text("outside text\n")
    patterns = {
        "": "glob_empty",
        "/etc/*.md": "glob_absolute",
        "../*.md": "contains_dotdot",
        "**/" * (MAX_GLOB_RECURSIVE_SEGMENTS + 1) + "*.md": "glob_too_recursive",
    }
    paths = {
        str(allowed / "id_rsa"): "denied_location",
        str(outside): "outside_allowed_roots",
        str(allowed / "link.md"): "symlink_path",
    }
    rooted = f'[ingest]\nallowed_roots = ["{allowed}"]\n'

    with (
        make_real_app(
            tmp_path, monkeypatch, mcp_enabled=True, toml_content=rooted, namespaces={_NAMESPACE_TOKEN: _NAMESPACE}
        ) as (client, cfg, admin_key),
        cli_against_app(client, admin_key, monkeypatch) as cli,
    ):
        for key in (admin_key, _NAMESPACE_TOKEN):
            interfaces = _ThreeInterfaces(client, cli, key, tmp_path)
            for pattern, reason in patterns.items():
                source = {"path": str(allowed), "glob_pattern": pattern}
                text = f"glob_pattern is unsafe: {reason}"
                assert interfaces.refusals("ingest_directory", source) == (text,) * 3, pattern
            for path, reason in paths.items():
                text = f"path is unsafe: {reason}"
                assert interfaces.refusals("ingest_file", {"path": path}) == (text,) * 3, path
        _nothing_stored(client, (admin_key, _NAMESPACE_TOKEN), cfg)


def test_e2e_unsafePatternAndPath_nonAdminWithoutRoots_sameTextOnAllThree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S20: with no ``allowed_roots`` a non-admin key may name no server path on any interface."""
    loose = tmp_path / "loose.md"
    loose.write_text("loose text\n")
    # Through TOML: the helper's ``namespaces`` argument would also set ``allowed_roots``.
    namespaced = f'[namespaces]\n{_NAMESPACE_TOKEN} = "{_NAMESPACE}"\n'
    with (
        make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=namespaced) as (client, cfg, admin_key),
        cli_against_app(client, admin_key, monkeypatch) as cli,
    ):
        assert not cfg.ingest.allowed_roots
        interfaces = _ThreeInterfaces(client, cli, _NAMESPACE_TOKEN, tmp_path)
        assert interfaces.refusals("ingest_file", {"path": str(loose)}) == (_ROOTS_REQUIRED_DETAIL,) * 3
        _nothing_stored(client, (admin_key, _NAMESPACE_TOKEN), cfg)


def test_e2e_invalidCollectionName_sameTextOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S19: a name nothing can be stored under, or unfit for a new collection, is refused with one text."""
    loose = tmp_path / "loose.md"
    loose.write_text("loose text\n")
    detail = (
        "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or "
        "digit; a new name has no '__' and no trailing '_'"
    )
    with (
        make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, cfg, key),
        cli_against_app(client, key, monkeypatch) as cli,
    ):
        interfaces = _ThreeInterfaces(client, cli, key, tmp_path)
        for name in ("bad name", "a__b", "trailing_"):
            assert interfaces.refusals("ingest_file", {"path": str(loose)}, name) == (detail,) * 3, name
        _nothing_stored(client, (key,), cfg)


def test_e2e_oversizedFileAndDocument_refusedOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S23: one file or one document over ``max_file_mb`` refuses the whole request with one message."""
    oversized_text = "word " * (1024 * 1024 // 4)
    oversized = tmp_path / "big.md"
    oversized.write_text(oversized_text)
    documents = [
        {"text": "small enough", "source_path": str(tmp_path / "absent" / "small.md")},
        {"text": oversized_text, "source_path": str(tmp_path / "absent" / "big.md")},
    ]
    with (
        make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=_ONE_MB_LIMIT) as (client, cfg, key),
        cli_against_app(client, key, monkeypatch) as cli,
    ):
        interfaces = _ThreeInterfaces(client, cli, key, tmp_path)
        assert interfaces.refusals("ingest_file", {"path": str(oversized)}) == (_TOO_LARGE_DETAIL,) * 3
        assert interfaces.refusals("ingest_documents", {"documents": documents}) == (_TOO_LARGE_DETAIL,) * 3
        _nothing_stored(client, (key,), cfg)
