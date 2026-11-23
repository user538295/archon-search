"""The MCP ``list_jobs`` and ``get_job`` tools on the real app, called through ``/mcp`` (BE-7)."""
from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from archon_search.jobs.model import JOB_CLASS_KINDS, JOB_KINDS, job_to_dict
from archon_search.types import JobStatus
from tests.integration.conftest import make_real_app, mcp_initialize, mcp_tool_call

pytestmark = pytest.mark.integration

_NS_A = "jobs-ns-a"
_NS_B = "jobs-ns-b"
_EPOCH = datetime.now(UTC) - timedelta(hours=1)  # recent: the store evicts old finished jobs on every write
_SENTINEL = "mcp-jobs-real-canary-5521"
_NOT_FOUND = {"error": "Job not found", "code": "not_found"}


def _seed(job_store: Any, namespace: str) -> dict[str, str]:
    """One DONE job of every kind in *namespace* (never queued, so no scheduler tick touches it); ``{kind: job_id}``."""
    ids: dict[str, str] = {}
    for minute, (cls, kind) in enumerate(JOB_CLASS_KINDS):
        stamp = (_EPOCH + timedelta(minutes=minute)).isoformat()
        job_id = f"{namespace}-{kind}"
        job_store.create_job(
            cls(job_id=job_id, status=JobStatus.DONE, created_at=stamp, updated_at=stamp, namespace=namespace)
        )
        ids[kind] = job_id
    return ids


def test_mcp_list_and_get_job_on_a_real_app_two_namespaces_and_all_ten_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_a, key_b = secrets.token_hex(32), secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={key_a: _NS_A, key_b: _NS_B}) as (
        client,
        _cfg,
        _default_key,
    ):
        ids_a = _seed(client.app.state.job_store, _NS_A)
        ids_b = _seed(client.app.state.job_store, _NS_B)
        job_store = client.app.state.job_store
        # S19: a dict result, a dict progress and paths come back untrimmed, as the shared render's source holds them.
        job_store.update(
            ids_a["export"],
            result={"archive": "/data/exports/a/x.tar.gz", "chunks": 3},
            progress={"processed": 2, "total": 3, "phase": "writing"},
            output_path="/data/exports/a/x.tar.gz",
        )
        job_store.update(ids_a["ingest"], result="12 chunks from /data/docs/a.md", source_path="/data/docs/a.md")
        session_a = mcp_initialize(client, key_a)
        session_b = mcp_initialize(client, key_b)

        def call(tool: str, **arguments: Any) -> dict[str, Any]:
            return mcp_tool_call(client, key_a, session_a, tool, arguments)

        everything = call("list_jobs", limit=200)
        assert everything["total"] == len(JOB_KINDS)
        assert {item["job_id"] for item in everything["items"]} == set(ids_a.values())
        assert everything["items"] == [job_to_dict(job_store.get(item["job_id"])) for item in everything["items"]]
        for kind in JOB_KINDS:
            only = call("list_jobs", kind=[kind])
            assert [item["job_id"] for item in only["items"]] == [ids_a[kind]]
            assert only["items"][0]["job_type"] == kind
            assert only["total"] == 1
        assert [item["job_type"] for item in call("list_jobs", kind=["ingest"])["items"]] == ["ingest"]

        for kind in ("export", "ingest"):
            assert call("get_job", job_id=ids_a[kind]) == job_to_dict(job_store.get(ids_a[kind]))
        mine = call("get_job", job_id=ids_a["export"])
        assert mine["job_type"] == "export"
        assert mine["result"] == {"archive": "/data/exports/a/x.tar.gz", "chunks": 3}
        assert mine["progress"] == {"processed": 2, "total": 3, "phase": "writing"}
        assert "code" not in mine
        foreign = call("get_job", job_id=ids_b["export"])
        unknown = call("get_job", job_id="no-such-job")
        assert foreign == unknown == _NOT_FOUND
        assert call("list_jobs", cursor=ids_b["export"])["code"] == "validation_error"

        # S16: the namespace is read per call: the same app, another key, the other namespace's jobs only.
        as_b = mcp_tool_call(client, key_b, session_b, "list_jobs", {"limit": 200})
        assert {item["job_id"] for item in as_b["items"]} == set(ids_b.values())
        assert mcp_tool_call(client, key_b, session_b, "get_job", {"job_id": ids_a["export"]}) == _NOT_FOUND
        assert mcp_tool_call(client, key_b, session_b, "get_job", {"job_id": ids_b["export"]})["job_id"] == ids_b["export"]


def test_mcp_jobs_record_no_telemetry_and_log_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """S35, S36: telemetry on, and no call, accepted or rejected, enqueues an entry, logs an error or logs the value."""
    with make_real_app(tmp_path, monkeypatch, telemetry_enabled=True, mcp_enabled=True) as (client, _cfg, api_key):
        ids = _seed(client.app.state.job_store, "default")
        enqueued: list[Any] = []
        monkeypatch.setattr(client.app.state.telemetry_writer, "enqueue", enqueued.append)
        session = mcp_initialize(client, api_key)

        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            assert mcp_tool_call(client, api_key, session, "list_jobs", {})["total"] == len(JOB_KINDS)
            assert mcp_tool_call(client, api_key, session, "get_job", {"job_id": ids["ingest"]})["job_id"] == ids["ingest"]
            assert mcp_tool_call(client, api_key, session, "get_job", {"job_id": _SENTINEL}) == _NOT_FOUND
            rejected = [
                mcp_tool_call(client, api_key, session, "list_jobs", {field: [_SENTINEL]}) for field in ("status", "kind", "source")
            ]
            rejected.append(mcp_tool_call(client, api_key, session, "list_jobs", {"cursor": _SENTINEL}))

    assert [body["code"] for body in rejected] == ["validation_error"] * 4
    assert _SENTINEL not in str(rejected).casefold()
    assert enqueued == []
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []
    assert _SENTINEL not in caplog.text.casefold()
