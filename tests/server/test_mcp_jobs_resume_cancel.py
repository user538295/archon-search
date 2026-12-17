"""The MCP ``resume_job`` and ``cancel_job`` tools as adapters on ``JobsService`` (BE-6)."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from archon_search.jobs.model import job_to_dict
from archon_search.jobs.store import JobStore
from archon_search.server import mcp as mcp_module
from archon_search.server.schemas import JobResponse
from archon_search.services.service_error import (
    DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
    JOB_NOT_FOUND_DETAIL,
    MIGRATION_JOB_NOT_CANCELLABLE_DETAIL,
    ServiceError,
    ServiceErrorKind,
)
from archon_search.types import ExportJob, IngestJob, JobStatus, MigrationJob
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp
from tests._mcp_tools import input_properties, registered_tools

_SENTINEL = "mcp-resume-cancel-echo-canary-5530"
_TOOLS = ("resume_job", "cancel_job")
_EPOCH = datetime.now(UTC) - timedelta(hours=1)  # recent: the store evicts old finished jobs on every write
_NOT_CONFIGURED = {"error": "job store not configured", "code": "internal_error"}
_NOT_FOUND = {"error": JOB_NOT_FOUND_DETAIL, "code": "not_found"}


def _job(job_id: str, status: JobStatus, *, namespace: str = "default", job_class: type[IngestJob] = ExportJob) -> IngestJob:
    stamp = _EPOCH.isoformat()
    return job_class(job_id=job_id, status=status, created_at=stamp, updated_at=stamp, namespace=namespace)


def _store(tmp_path: Path, *jobs: IngestJob) -> JobStore:
    store = JobStore(path=tmp_path / "jobs.json")
    for job in jobs:
        store.create_job(job)
    return store


def _app(**kwargs: Any) -> StubFastMCP:
    with stubbed_fastmcp():
        return mcp_module.create_app(MagicMock(), "configured-default", **kwargs)


def _call(app: StubFastMCP, tool: str, **arguments: Any) -> Any:
    return asyncio.run(app.tools[tool](**arguments))


@pytest.mark.usefixtures("real_mcp_auth_context")
@pytest.mark.parametrize("tool", _TOOLS)
def test_resume_and_cancel_refuse_without_identity_before_any_service_is_built(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    from fastmcp.exceptions import ToolError

    builder = MagicMock()
    monkeypatch.setattr(mcp_module, "build_jobs_service", builder)
    store = MagicMock()

    for job_store in (None, store):
        app = _app(job_store=job_store)
        with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
            _call(app, tool, job_id="")

    builder.assert_not_called()
    store.get.assert_not_called()
    store.transition.assert_not_called()


@pytest.mark.parametrize("tool", _TOOLS)
def test_both_tools_answer_job_store_not_configured_and_are_registered_without_a_store(tool: str) -> None:
    assert set(_TOOLS) <= set(registered_tools(None))

    assert _call(_app(), tool, job_id="x") == _NOT_CONFIGURED


def test_resume_job_returns_the_shared_render_of_the_queued_job_and_changes_only_the_status(tmp_path: Path) -> None:
    failed = _job("failed", JobStatus.FAILED)
    failed.error = "process_restart"
    failed.progress = {"processed": 2, "total": 5}
    store = _store(tmp_path, failed, _job("done", JobStatus.DONE), _job("theirs", JobStatus.FAILED, namespace="other"))
    app = _app(job_store=store)

    body = _call(app, "resume_job", job_id="failed")

    assert body == job_to_dict(store.get("failed"))
    assert (body["status"], body["error"], body["progress"]) == ("QUEUED", "process_restart", {"processed": 2, "total": 5})
    assert "code" not in body
    assert _call(app, "resume_job", job_id="failed") == {
        "error": "job is QUEUED; only a FAILED job can be resumed",
        "code": "job_not_failed",
    }
    assert _call(app, "resume_job", job_id="theirs") == _NOT_FOUND
    assert _call(app, "resume_job", job_id="unknown") == _NOT_FOUND
    assert store.get("theirs").status is JobStatus.FAILED


def test_cancel_job_returns_the_shared_render_for_queued_active_and_finished_jobs(tmp_path: Path) -> None:
    store = _store(
        tmp_path,
        _job("queued", JobStatus.QUEUED),
        _job("running", JobStatus.RUNNING),
        _job("done", JobStatus.DONE),
        _job("theirs", JobStatus.QUEUED, namespace="other"),
    )
    app = _app(job_store=store)

    queued = _call(app, "cancel_job", job_id="queued")
    running = _call(app, "cancel_job", job_id="running")
    done = _call(app, "cancel_job", job_id="done")

    assert queued == job_to_dict(store.get("queued"))
    assert queued["status"] == "CANCELLED"
    assert running == job_to_dict(store.get("running"))
    assert running["status"] == "CANCELLING"
    assert done == job_to_dict(store.get("done"))
    assert done["status"] == "DONE"
    assert _call(app, "cancel_job", job_id="theirs") == _NOT_FOUND
    assert store.get("theirs").status is JobStatus.QUEUED
    assert _call(app, "resume_job", job_id="queued") == {
        "error": "job is CANCELLED; only a FAILED job can be resumed",
        "code": "job_not_failed",
    }


@pytest.mark.parametrize(
    ("tool", "kind", "detail", "code"),
    [
        ("resume_job", ServiceErrorKind.JOB_NOT_FOUND, None, "not_found"),
        ("resume_job", ServiceErrorKind.JOB_NOT_RESUMABLE, None, "job_not_resumable"),
        ("resume_job", ServiceErrorKind.JOB_NOT_FAILED, "job is DONE; only a FAILED job can be resumed", "job_not_failed"),
        ("resume_job", ServiceErrorKind.JOB_SOURCE_NOT_FOUND, None, "source_not_found"),
        ("resume_job", ServiceErrorKind.JOB_STORE_WRITE_FAILED, None, "internal_error"),
        ("cancel_job", ServiceErrorKind.JOB_NOT_FOUND, None, "not_found"),
        ("cancel_job", ServiceErrorKind.JOB_NOT_CANCELLABLE, DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL, "job_not_cancellable"),
        ("cancel_job", ServiceErrorKind.JOB_NOT_CANCELLABLE, MIGRATION_JOB_NOT_CANCELLABLE_DETAIL, "job_not_cancellable"),
        ("cancel_job", ServiceErrorKind.JOB_STORE_WRITE_FAILED, None, "internal_error"),
    ],
)
def test_every_service_error_kind_maps_to_error_and_code_without_a_per_kind_branch(
    monkeypatch: pytest.MonkeyPatch, tool: str, kind: ServiceErrorKind, detail: str | None, code: str
) -> None:
    error = ServiceError(kind, detail)
    service = MagicMock()
    service.resume.side_effect = error
    service.cancel.side_effect = error
    monkeypatch.setattr(mcp_module, "build_jobs_service", MagicMock(return_value=service))

    result = _call(_app(job_store=MagicMock()), tool, job_id="x")

    assert result == {"error": error.detail, "code": code}


@pytest.mark.parametrize("tool", _TOOLS)
def test_a_failed_render_answers_the_fixed_schema_validation_text_logged_and_never_echoed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, tool: str
) -> None:
    def _invalid(_outcome: Any) -> JobResponse:
        return JobResponse.model_validate({"job_id": _SENTINEL})

    monkeypatch.setattr(mcp_module, "render_job_outcome", _invalid)
    status = JobStatus.FAILED if tool == "resume_job" else JobStatus.QUEUED
    app = _app(job_store=_store(tmp_path, _job("x", status)))

    with caplog.at_level(logging.ERROR, logger=mcp_module.logger.name):
        result = _call(app, tool, job_id="x")

    assert result == {"error": f"{tool} response failed schema validation", "code": "schema_validation_error"}
    assert _SENTINEL not in str(result)
    assert any(f"{tool}: response schema validation failed" in r.getMessage() for r in caplog.records)


def test_the_jobs_service_is_built_on_the_first_call_and_shared_by_all_four_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    builder = MagicMock(side_effect=mcp_module.build_jobs_service)
    monkeypatch.setattr(mcp_module, "build_jobs_service", builder)
    store = _store(tmp_path, _job("a", JobStatus.FAILED), _job("b", JobStatus.QUEUED))
    app = _app(job_store=store)
    builder.assert_not_called()

    _call(app, "resume_job", job_id="a")
    _call(app, "cancel_job", job_id="b")
    _call(app, "get_job", job_id="a")
    _call(app, "list_jobs")

    builder.assert_called_once_with(store)


def test_both_tools_are_async_annotated_described_and_off_the_search_and_disconnect_lists() -> None:
    tools = registered_tools(None)
    resume, cancel = tools["resume_job"], tools["cancel_job"]

    for tool in (resume, cancel):
        assert input_properties(tool) == {"job_id"}
        assert tool.to_mcp_tool().input_schema.get("required") == ["job_id"]
        assert asyncio.iscoroutinefunction(tool.fn)
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is False
        assert tool.annotations.open_world_hint is False
    assert resume.annotations.destructive_hint is False
    assert cancel.annotations.destructive_hint is True
    assert cancel.annotations.idempotent_hint is True
    assert not set(_TOOLS) & mcp_module.SEARCH_TOOL_NAMES

    resume_text = " ".join((resume.description or "").split())
    for phrase in ("FAILED", "QUEUED", "get_job", "export", "from the beginning", "import", "migration", "Job not found"):
        assert phrase in resume_text, f"{phrase!r} is missing from the resume_job description"
    cancel_text = " ".join((cancel.description or "").split())
    for phrase in (
        "get_job",
        "CANCELLING",
        "CANCELLED",
        "batches",
        "cannot be resumed",
        "migration",
        "community rebuild",
        "metadata reindex",
        "sync",
        "description",
    ):
        assert phrase in cancel_text, f"{phrase!r} is missing from the cancel_job description"


def test_a_migration_job_is_refused_by_its_class_text_through_the_real_service(tmp_path: Path) -> None:
    running = _job("migrating", JobStatus.RUNNING, job_class=MigrationJob)
    app = _app(job_store=_store(tmp_path, running))

    assert _call(app, "cancel_job", job_id="migrating") == {
        "error": MIGRATION_JOB_NOT_CANCELLABLE_DETAIL,
        "code": "job_not_cancellable",
    }
