"""Shared jobs wire render (C8): domain jobs to ``JobResponse`` / ``JobListResponse``, and the 422 declaration (C5)."""
from __future__ import annotations

from fastapi import FastAPI, Query

from archon_search.jobs.model import JOB_CLASS_KINDS, job_to_dict
from archon_search.server.schemas import (
    ErrorDetail,
    JobListResponse,
    JobResponse,
    jobs_422_response,
    render_job_outcome,
    render_jobs_list_outcome,
)
from archon_search.services.jobs_service import JobsListOutcome
from archon_search.types import ExportJob, ImportJob, IngestJob, JobStatus, MigrationJob

_STAMP = "2026-01-01T00:00:00+00:00"


def _base(cls: type[IngestJob] = IngestJob, **overrides: object) -> IngestJob:
    fields: dict[str, object] = {
        "job_id": "job-1",
        "status": JobStatus.DONE,
        "created_at": _STAMP,
        "updated_at": _STAMP,
    }
    fields.update(overrides)
    return cls(**fields)  # type: ignore[arg-type]


def test_render_job_outcome_maps_all_18_fields_field_for_field() -> None:
    job = _base(
        MigrationJob,
        result={"ok": True},
        error="boom",
        namespace="team-a",
        progress={"processed": 1, "total": 2, "phase": "x"},
        collection="docs",
        retry_count=2,
        migrations_applied=["m1"],
        backup_confirmed=True,
    )
    expected = {
        "job_id": "job-1",
        "status": "DONE",
        "created_at": _STAMP,
        "updated_at": _STAMP,
        "result": {"ok": True},
        "error": "boom",
        "namespace": "team-a",
        "progress": {"processed": 1, "total": 2, "phase": "x"},
        "source": "user",
        "source_path": "",
        "collection": "docs",
        "retry_count": 2,
        "output_path": None,
        "archive_path": None,
        "kind": job.kind.value,  # type: ignore[attr-defined]
        "migrations_applied": ["m1"],
        "backup_confirmed": True,
        "job_type": "migration",
    }

    response = render_job_outcome(job)

    assert isinstance(response, JobResponse)
    assert len(expected) == 18
    assert response.model_dump() == expected
    assert set(expected) == set(job_to_dict(job))
    assert response.job_type == "migration"

    export = render_job_outcome(_base(ExportJob, output_path="/o"))
    assert export.job_type == dict(JOB_CLASS_KINDS)[ExportJob]
    assert export.output_path == "/o"
    imported = render_job_outcome(_base(ImportJob, archive_path="/a"))
    assert (imported.job_type, imported.archive_path) == (dict(JOB_CLASS_KINDS)[ImportJob], "/a")


def test_render_keeps_result_as_a_string_or_an_object_and_progress_as_an_object_or_null() -> None:
    nested = {"paths": ["/a/b", "/c"], "n": {"deep": [1, 2, 3]}}
    as_object = render_job_outcome(_base(result=nested, progress={"processed": 3, "total": 9, "phase": "p"}))
    assert as_object.result == nested
    assert as_object.progress == {"processed": 3, "total": 9, "phase": "p"}

    as_string = render_job_outcome(_base(result="/very/long/path/" + "x" * 5000))  # type: ignore[arg-type]
    assert as_string.result == "/very/long/path/" + "x" * 5000
    assert render_job_outcome(_base()).progress is None


def test_render_jobs_list_outcome_maps_items_next_cursor_and_total() -> None:
    jobs = [_base(job_id="a"), _base(ExportJob, job_id="b")]
    response = render_jobs_list_outcome(JobsListOutcome(items=jobs, next_cursor="cur", total=7))

    assert isinstance(response, JobListResponse)
    assert [item.job_id for item in response.items] == ["a", "b"]
    assert [item.job_type for item in response.items] == ["ingest", "export"]
    assert (response.next_cursor, response.total) == ("cur", 7)

    empty = render_jobs_list_outcome(JobsListOutcome(items=[], next_cursor=None, total=0))
    assert empty.model_dump() == {"items": [], "next_cursor": None, "total": 0}


def test_jobs_422_response_documents_both_body_shapes_with_a_jobs_description() -> None:
    app = FastAPI()

    @app.get("/probe", responses={422: jobs_422_response()})
    def probe(limit: int = Query(1)) -> ErrorDetail:
        return ErrorDetail(detail=str(limit))

    @app.get("/default-validation")
    def default_validation(limit: int = Query(1)) -> None: ...

    @app.get("/uses-error-detail", responses={404: {"model": ErrorDetail}})
    def uses_error_detail() -> None: ...

    spec = app.openapi()
    entry = spec["paths"]["/probe"]["get"]["responses"]["422"]

    assert entry["content"]["application/json"]["schema"] == {
        "anyOf": [
            {"$ref": "#/components/schemas/HTTPValidationError"},
            {"$ref": "#/components/schemas/ErrorDetail"},
        ]
    }
    assert {"HTTPValidationError", "ErrorDetail"} <= set(spec["components"]["schemas"])
    description = entry["description"]
    assert all(word in description for word in ("HTTPValidationError", "ErrorDetail", "kind", "source", "cursor"))
    assert "communities" not in description.lower()


def test_jobs_422_response_returns_a_fresh_dict_each_call() -> None:
    first, second = jobs_422_response(), jobs_422_response()

    first["content"]["application/json"]["schema"]["anyOf"].append({"$ref": "#/components/schemas/X"})

    assert second["content"]["application/json"]["schema"]["anyOf"] == [
        {"$ref": "#/components/schemas/HTTPValidationError"},
        {"$ref": "#/components/schemas/ErrorDetail"},
    ]
