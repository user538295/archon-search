"""The MCP ``list_jobs`` and ``get_job`` tools as adapters on ``JobsService`` (BE-7)."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from archon_search.jobs.model import JOB_KINDS, JOB_SOURCES, JOB_STATUSES, job_to_dict
from archon_search.jobs.store import JobStore
from archon_search.server import mcp as mcp_module
from archon_search.server.schemas import JobResponse
from archon_search.services.jobs_command import (
    KIND_NOT_ALLOWED_DETAIL,
    SOURCE_NOT_ALLOWED_DETAIL,
    STATUS_NOT_ALLOWED_DETAIL,
)
from archon_search.services.jobs_service import CURSOR_STALE_DETAIL
from archon_search.services.list_limits import LIMIT_OUT_OF_RANGE_DETAIL
from archon_search.types import IngestJob, JobStatus
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp
from tests._mcp_tools import input_properties, registered_tools

_SENTINEL = "mcp-jobs-echo-canary-4417"
_EPOCH = datetime.now(UTC) - timedelta(hours=1)  # recent: the store evicts old finished jobs on every write
_TOOLS = ("list_jobs", "get_job")
_NOT_CONFIGURED = {"error": "job store not configured", "code": "internal_error"}


def _job(job_id: str, *, minute: int = 0, namespace: str = "default") -> IngestJob:
    stamp = (_EPOCH + timedelta(minutes=minute)).isoformat()
    return IngestJob(
        job_id=job_id,
        status=JobStatus.DONE,
        created_at=stamp,
        updated_at=stamp,
        namespace=namespace,
    )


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


def _arguments(tool: str) -> dict[str, Any]:
    return {"job_id": "x"} if tool == "get_job" else {}


@pytest.mark.usefixtures("real_mcp_auth_context")
@pytest.mark.parametrize("tool", _TOOLS)
def test_mcp_jobs_without_identity_is_refused_before_a_service_is_built(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    from fastmcp.exceptions import ToolError

    builder = MagicMock()
    monkeypatch.setattr(mcp_module, "build_jobs_service", builder)
    store = MagicMock()
    # An invalid argument on every other count: no validation ran first.
    arguments = {"limit": 0, "status": [_SENTINEL]} if tool == "list_jobs" else {"job_id": ""}

    for job_store in (None, store):
        app = _app(job_store=job_store)
        with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
            _call(app, tool, **arguments)

    builder.assert_not_called()
    store.list.assert_not_called()
    store.get.assert_not_called()


@pytest.mark.parametrize("tool", _TOOLS)
def test_mcp_jobs_without_a_store_answers_job_store_not_configured_and_both_tools_register(tool: str) -> None:
    assert set(_TOOLS) <= set(registered_tools(None))

    assert _call(_app(), tool, **_arguments(tool)) == _NOT_CONFIGURED


def test_mcp_list_jobs_returns_the_shared_render_newest_first_with_total(tmp_path: Path) -> None:
    store = _store(tmp_path, _job("a", minute=1), _job("b", minute=2), _job("c", minute=3), _job("o", namespace="other"))

    result = _call(_app(job_store=store), "list_jobs", limit=2)

    assert [item["job_id"] for item in result["items"]] == ["c", "b"]
    assert result["items"] == [job_to_dict(store.get(job_id)) for job_id in ("c", "b")]
    assert (result["next_cursor"], result["total"]) == ("b", 3)
    second_page = _call(_app(job_store=store), "list_jobs", limit=2, cursor="b")
    assert [item["job_id"] for item in second_page["items"]] == ["a"]
    assert second_page["next_cursor"] is None


def test_mcp_list_jobs_filters_case_insensitively_and_an_empty_filter_means_none(tmp_path: Path) -> None:
    store = _store(tmp_path, _job("a", minute=1))
    app = _app(job_store=store)

    assert _call(app, "list_jobs", status=["done"], kind=["INGEST"], source=["User"])["total"] == 1
    assert _call(app, "list_jobs", status=["failed"])["total"] == 0
    assert _call(app, "list_jobs", status=[], kind=[], source=[], cursor=None)["total"] == 1


def test_mcp_get_job_returns_the_shared_render_and_other_namespaces_read_not_found(tmp_path: Path) -> None:
    structured = _job("structured")
    structured.result = {"archive": "/data/exports/x.tar.gz", "chunks": 3}
    structured.progress = {"processed": 2, "total": 3, "phase": "writing"}
    structured.source_path = "/data/docs/a.md"
    store = _store(tmp_path, _job("mine"), structured, _job("theirs", namespace="other"))
    app = _app(job_store=store)

    body = _call(app, "get_job", job_id="mine")

    assert body == job_to_dict(store.get("mine"))
    assert "code" not in body
    assert _call(app, "get_job", job_id="structured") == job_to_dict(store.get("structured"))
    assert _call(app, "get_job", job_id="structured")["result"] == {"archive": "/data/exports/x.tar.gz", "chunks": 3}
    not_found = {"error": "Job not found", "code": "not_found"}
    assert _call(app, "get_job", job_id="theirs") == not_found
    assert _call(app, "get_job", job_id="unknown") == not_found
    assert _call(app, "get_job", job_id="") == not_found


@pytest.mark.parametrize(
    ("arguments", "detail"),
    [
        ({"limit": 0}, LIMIT_OUT_OF_RANGE_DETAIL),
        ({"limit": 201}, LIMIT_OUT_OF_RANGE_DETAIL),
        ({"status": [_SENTINEL]}, STATUS_NOT_ALLOWED_DETAIL),
        ({"kind": [_SENTINEL]}, KIND_NOT_ALLOWED_DETAIL),
        ({"source": [_SENTINEL]}, SOURCE_NOT_ALLOWED_DETAIL),
        ({"cursor": _SENTINEL}, CURSOR_STALE_DETAIL),
        ({"cursor": ""}, CURSOR_STALE_DETAIL),
    ],
)
def test_mcp_jobs_keep_their_codes_and_never_echo_a_rejected_value(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, arguments: dict[str, Any], detail: str
) -> None:
    app = _app(job_store=_store(tmp_path, _job("a")))

    with caplog.at_level(logging.DEBUG):
        result = _call(app, "list_jobs", **arguments)

    assert result == {"error": detail, "code": "validation_error"}
    assert _SENTINEL not in str(result).casefold()
    assert _SENTINEL not in caplog.text.casefold()


@pytest.mark.parametrize("tool", _TOOLS)
def test_mcp_jobs_response_that_fails_its_schema_answers_schema_validation_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, tool: str
) -> None:
    def _invalid(_outcome: Any) -> JobResponse:
        return JobResponse.model_validate({"job_id": _SENTINEL})

    monkeypatch.setattr(mcp_module, "render_job_outcome" if tool == "get_job" else "render_jobs_list_outcome", _invalid)
    app = _app(job_store=_store(tmp_path, _job("x")))

    with caplog.at_level(logging.ERROR, logger=mcp_module.logger.name):
        result = _call(app, tool, **_arguments(tool))

    assert result == {"error": f"{tool} response failed schema validation", "code": "schema_validation_error"}
    assert _SENTINEL not in str(result)
    assert any(f"{tool}: response schema validation failed" in r.getMessage() for r in caplog.records)


def test_mcp_jobs_service_is_built_on_the_first_call_and_only_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    builder = MagicMock(side_effect=mcp_module.build_jobs_service)
    monkeypatch.setattr(mcp_module, "build_jobs_service", builder)
    store = _store(tmp_path, _job("a"))
    app = _app(job_store=store)
    builder.assert_not_called()

    _call(app, "list_jobs")
    _call(app, "get_job", job_id="a")

    builder.assert_called_once_with(store)


def test_mcp_jobs_descriptions_say_kind_is_the_job_type_and_how_to_poll() -> None:
    tools = registered_tools(None)
    listing, getting = tools["list_jobs"], tools["get_job"]

    assert input_properties(listing) == {"status", "kind", "source", "limit", "cursor"}
    assert listing.to_mcp_tool().input_schema.get("required") is None
    assert input_properties(getting) == {"job_id"}
    assert getting.to_mcp_tool().input_schema.get("required") == ["job_id"]
    text = " ".join((listing.description or "").split())
    assert "job_type" in text
    assert "not its own ``kind`` field" in text
    assert "default" in text and "50" in text
    assert "next_cursor" in text
    for value in (*JOB_STATUSES, *JOB_KINDS, *JOB_SOURCES):
        assert value in text, f"the allowed value {value!r} is missing from the list_jobs description"
    poll = " ".join((getting.description or "").split())
    assert "job_type" in poll
    assert "own ``kind`` field" in poll
    for word in ("get_job", "DONE", "FAILED", "FAILED_EXPIRED", "CANCELLED", "result", "error"):
        assert word in poll
    assert asyncio.iscoroutinefunction(listing.fn) and asyncio.iscoroutinefunction(getting.fn)


def test_mcp_jobs_are_not_on_the_disconnect_cancel_list() -> None:
    assert not set(_TOOLS) & mcp_module.SEARCH_TOOL_NAMES
