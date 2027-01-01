"""``POST /ingest`` through the ingest service: today's requests unchanged (S43) and MCP's refusals (S12-S23, S29)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from archon_search import constants
from archon_search.collection_meta import CollectionMeta
from archon_search.config import resolve_active_model
from archon_search.store import STORE_SCHEMA_VERSION
from tests.integration.conftest import (
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_ONE_MB = 1024 * 1024
_MAX_FILE_MB_TOML = "[ingest]\nmax_file_mb = 1\n"
_BODY_CAP_TOML = "[server]\nmax_request_body_mb = 1\n"
_TICKET_FIELDS = {"job_id", "status", "namespace", "collection", "source_path"}
_NAME_RULE_DETAIL = (
    "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or digit; "
    "a new name has no '__' and no trailing '_'"
)


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _jobs(client: Any) -> list[Any]:
    return client.app.state.job_store.list()


def _documents(client: Any, key: str, collection: str) -> int:
    return client.get(f"/collections/{collection}/documents", headers=_auth(key)).json()["total"]


def _wait_terminal(client: Any, key: str, job_id: str) -> dict[str, Any]:
    wait_for_job_done(client, job_id, what="ingest")
    return client.get(f"/jobs/{job_id}", headers=_auth(key)).json()


def test_restIngest_validRequestsUnchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.txt").write_text("alpha text\n")
    file = tmp_path / "one.txt"
    file.write_text("one text\n")
    big = tmp_path / "big.txt"
    big.write_bytes(b"x" * (_ONE_MB + 1))
    with make_real_app(tmp_path, monkeypatch, toml_content=_MAX_FILE_MB_TOML) as (client, _, key):

        def post(body: dict[str, Any], **headers: str) -> Any:
            return client.post("/ingest", json=body, headers={**_auth(key), **headers})

        requests: list[tuple[dict[str, Any], str | None, str, str]] = [
            ({"collection": "files", "path": str(file)}, None, str(file.resolve()), "http"),
            ({"collection": "folders", "path": str(folder)}, "mcp", str(folder.resolve()), "mcp"),
            (
                {
                    "collection": "texts",
                    "documents": [{"text": "sent text", "source_path": "/virtual/a.md"}],
                    "chunk_ttl_seconds": 3600,
                    "chunk_scopes": ["team-a"],
                },
                "nonsense",
                "",
                "http",
            ),
        ]
        for body, header, source_path, ingested_by in requests:
            response = post(body, **({} if header is None else {"X-Ingested-By": header}))
            assert response.status_code == 202, response.text
            ticket = response.json()
            assert _TICKET_FIELDS <= ticket.keys()
            assert (ticket["status"], ticket["namespace"], ticket["collection"], ticket["source_path"]) == (
                "PENDING", "default", body["collection"], source_path,
            )
            assert "ingest_options" not in ticket
            job = _wait_terminal(client, key, ticket["job_id"])
            assert job["result"]["warnings"] == [] and "file_results" not in job["result"], job
            options = client.app.state.job_store.get(ticket["job_id"]).ingest_options
            if "documents" in body:
                assert options is None
            else:
                assert (options.submitted_path, options.ingested_by) == (body["path"], ingested_by)
            assert _documents(client, key, body["collection"]) == 1

        jobs = len(_jobs(client))
        unsafe = post({"collection": "docs", "path": "relative/x"})
        assert (unsafe.status_code, unsafe.json()) == (400, {"detail": "path is unsafe: not_absolute"})
        too_large = post({"collection": "docs", "path": str(big)})
        assert (too_large.status_code, too_large.json()["detail"]["code"]) == (413, "file_too_large")
        for field, value, message in (
            ("collection", "", "collection must be non-empty"),
            ("chunk_ttl_seconds", True, "chunk_ttl_seconds must be an integer, not a boolean"),
            ("chunk_scopes", [""], "each scope string must be 1–255 chars; got 0"),
        ):
            refused = post({"collection": "docs", "path": str(file), field: value})
            assert refused.status_code == 422
            assert [e["msg"] for e in refused.json()["detail"]] == [f"Value error, {message}"]

        monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", 0.05)
        lock = client.app.state.search_store.lock_for("docs")
        client.portal.call(lock.acquire)
        busy = post({"collection": "docs", "path": str(file)})
        client.portal.call(lock.release)
        assert (busy.status_code, busy.headers["Retry-After"]) == (503, "1")
        assert busy.json() == {
            "detail": "collection is busy with another write; retry after Retry-After seconds",
            "code": "store_busy",
        }
        client.app.state.config.ingest.max_concurrent_tasks = 0
        capped = post({"collection": "docs", "path": str(file)})
        assert (capped.status_code, capped.headers["Retry-After"]) == (503, "1")
        assert capped.json() == {
            "detail": "too many ingest jobs are running; retry after Retry-After seconds",
            "code": "ingest_busy",
        }
        assert len(_jobs(client)) == jobs


def test_restIngest_newRefusals_422StringDetail_noJob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "one.txt"
    file.write_text("one text\n")
    document = {"text": "sent text", "source_path": "/virtual/a.md"}
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        cases: list[tuple[dict[str, Any], str]] = [
            ({"path": str(file), "documents": [document]}, "give either path or documents, not both"),
            ({}, "give path or documents"),
            ({"documents": []}, "documents must not be empty"),
        ]
        cases += [
            ({"collection": name, "path": str(file)}, _NAME_RULE_DETAIL)
            for name in ("no/slash", "new__name", "trailing_", "_lead", "a" * 65)
        ]
        for body, detail in cases:
            response = client.post("/ingest", json={"collection": "docs", **body}, headers=_auth(key))
            assert (response.status_code, response.json()) == (422, {"detail": detail}), body

        for source_path, reason in (("relative.md", "not_absolute"), ("/a/../b.md", "contains_dotdot")):
            body = {"collection": "docs", "documents": [document, {"text": "x", "source_path": source_path}]}
            response = client.post("/ingest", json=body, headers=_auth(key))
            assert (response.status_code, response.json()) == (
                400, {"detail": f"documents[1].source_path is unsafe: {reason}"},
            )
        assert _jobs(client) == []


def test_restPattern_folderOnly_refusedWithFileOrDocuments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "folder"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.md").write_text("alpha text\n")
    (folder / "sub" / "b.md").write_text("beta text\n")
    (folder / "c.txt").write_text("gamma text\n")
    file = folder / "a.md"
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):

        def post(body: dict[str, Any]) -> Any:
            return client.post("/ingest", json=body, headers=_auth(key))

        response = post({"collection": "narrowed", "path": str(folder), "glob_pattern": "**/*.md"})
        assert response.status_code == 202, response.text
        job = _wait_terminal(client, key, response.json()["job_id"])
        assert "file_results" not in job["result"], job
        listed = client.get("/collections/narrowed/documents", headers=_auth(key)).json()["items"]
        assert sorted(Path(item["source_path"]).name for item in listed) == ["a.md", "b.md"]
        assert client.app.state.job_store.get(job["job_id"]).ingest_options.glob_pattern == "**/*.md"

        # "every file" is no pattern, so a single file takes it.
        response = post({"collection": "single", "path": str(file), "glob_pattern": "**/*"})
        assert response.status_code == 202, response.text
        job = _wait_terminal(client, key, response.json()["job_id"])
        assert job["status"] == "DONE" and "file_results" not in job["result"], job
        assert _documents(client, key, "single") == 1

        jobs = len(_jobs(client))
        needs_folder = (422, {"detail": "glob_pattern applies to a directory path only"})
        for content in ({"path": str(file)}, {"documents": [{"text": "x", "source_path": "/virtual/a.md"}]}):
            refused = post({"collection": "docs", "glob_pattern": "*.md", **content})
            assert (refused.status_code, refused.json()) == needs_folder, content
        unsafe = post({"collection": "docs", "path": str(folder), "glob_pattern": "../*.md"})
        assert (unsafe.status_code, unsafe.json()) == (400, {"detail": "glob_pattern is unsafe: contains_dotdot"})
        assert len(_jobs(client)) == jobs


def test_restIngest_storedDunderName_stillLoads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        store = client.app.state.search_store
        for name in ("old__name", "old_"):
            client.portal.call(
                store.update_collection_meta,
                CollectionMeta(
                    name=name,
                    namespace="default",
                    active_embedding_model=resolve_active_model(None, cfg),
                    schema_version=STORE_SCHEMA_VERSION,
                ),
            )
            body = {"collection": name, "documents": [{"text": "sent text", "source_path": "/virtual/a.md"}]}
            response = client.post("/ingest", json=body, headers=_auth(key))
            assert response.status_code == 202, response.text
            _wait_terminal(client, key, response.json()["job_id"])
            assert _documents(client, key, name) == 1


def test_restIngest_pathAndSizeRefusals_likeMcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "one.txt"
    file.write_text("one text\n")
    big = tmp_path / "big.txt"
    big.write_bytes(b"x" * (_ONE_MB + 1))
    link = tmp_path / "link.txt"
    os.symlink(file, link)
    missing = tmp_path / "absent"
    document = {"text": "sent text", "source_path": "/virtual/a.md"}
    tenant_key = "f" * 64
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, toml_content=_MAX_FILE_MB_TOML, namespaces={tenant_key: "tenant"}
    ) as (client, cfg, key):
        sessions = {k: mcp_initialize(client, k) for k in (key, tenant_key)}
        denied = Path(cfg.db_path) / "x.txt"

        def rest(caller: str, body: dict[str, Any]) -> Any:
            return client.post("/ingest", json={"collection": "docs", **body}, headers=_auth(caller))

        def mcp(caller: str, tool: str, arguments: dict[str, Any]) -> Any:
            return mcp_tool_call(client, caller, sessions[caller], tool, {"collection": "docs", **arguments})

        for caller, path in (
            (key, denied),
            (tenant_key, denied),
            (key, link),
            (tenant_key, link),
            (tenant_key, tmp_path.parent / "outside.txt"),
        ):
            response = rest(caller, {"path": str(path)})
            assert response.status_code == 400, (path, response.text)
            assert mcp(caller, "ingest_file", {"path": str(path)}) == {
                "error": response.json()["detail"], "code": "path_unsafe",
            }

        oversized_document = [{"text": "x" * (_ONE_MB + 1), "source_path": "/virtual/big.md"}]
        for body, tool in (({"path": str(big)}, "ingest_file"), ({"documents": oversized_document}, "ingest_documents")):
            response = rest(key, body)
            assert response.status_code == 413, response.text
            detail = response.json()["detail"]
            assert mcp(key, tool, body) == {"error": detail["message"], "code": detail["code"]}
        for field, value in (("chunk_ttl_seconds", 0), ("chunk_scopes", [""])):
            for body, tool in (({"path": str(file)}, "ingest_file"), ({"documents": [document]}, "ingest_documents")):
                response = rest(key, {**body, field: value})
                assert response.status_code == 422, response.text
                [error] = response.json()["detail"]
                message = error["msg"].removeprefix("Value error, ")
                assert mcp(key, tool, {**body, field: value}) == {"error": message, "code": "invalid_parameter"}
        # Both bad: REST lists both, MCP answers the first.
        both = {"path": str(file), "chunk_ttl_seconds": 0, "chunk_scopes": [""]}
        response = rest(key, both)
        assert response.status_code == 422, response.text
        first, _second = (error["msg"].removeprefix("Value error, ") for error in response.json()["detail"])
        assert first.startswith("chunk_ttl_seconds "), first  # C1's field order: the expiry before the tags
        assert mcp(key, "ingest_file", both) == {"error": first, "code": "invalid_parameter"}
        assert _jobs(client) == []

        not_found = f"path does not exist or is not a file/directory: {missing}"
        assert mcp(key, "ingest_file", {"path": str(missing)}) == {"error": not_found, "code": "path_not_found"}
        assert client.get("/collections/docs/documents", headers=_auth(key)).status_code == 404
        response = rest(key, {"path": str(missing)})
        assert response.status_code == 202, response.text
        with pytest.raises(pytest.fail.Exception, match="FAILED"):
            wait_for_job_done(client, response.json()["job_id"], what="ingest")
        assert client.app.state.job_store.get(response.json()["job_id"]).error == not_found
        assert _documents(client, key, "docs") == 0


def test_oversizedBody_refusedOnRestAndMcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    document = {"text": "x" * (_ONE_MB + 1), "source_path": "/virtual/big.md"}
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=_BODY_CAP_TOML) as (client, _, key):
        arguments = {"collection": "docs", "documents": [document]}
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "ingest_documents", "arguments": arguments},
        }
        for url, body in (("/ingest", arguments), ("/mcp", call)):
            response = client.post(url, json=body, headers=_auth(key))
            assert (response.status_code, response.json()["code"]) == (413, "request_body_too_large"), url
        assert _jobs(client) == []
