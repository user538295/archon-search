"""BE-5 — MCP ingest_file error code propagation + IngestResultSchema.code field.

Tests:
- test_mcp_ingest_result_schema_code_field_defaults_none
    IngestResultSchema.code is None when not set.
- test_mcp_ingest_result_schema_code_field_set
    IngestResultSchema.from_result() maps code="file_too_large" from IngestResult.
- test_mcp_ingest_file_too_large_code
    MCP ingest_file with an oversized file → the ``file_too_large`` refusal, not a result.

Scenario S4 (unit half): MCP answers code="file_too_large" for an oversized file.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._types import IngestError
from archon_search.config import SearchConfig
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp
from tests._mcp_ingest_state import ingest_app_state


def _make_app(pipeline: MagicMock, config: SearchConfig | None = None) -> StubFastMCP:
    with stubbed_fastmcp():
        from archon_search.server import mcp as mcp_module
        return mcp_module.create_app(  # type: ignore[call-arg]
            pipeline, "default", writer=None, app_state=ingest_app_state(pipeline, config)
        )


# ---------------------------------------------------------------------------
# IngestResultSchema.code field tests
# ---------------------------------------------------------------------------


def test_mcp_ingest_result_schema_code_field_defaults_none() -> None:
    """IngestResultSchema.code is None when IngestResult.code is not set."""
    from archon_search._types import IngestResult
    from archon_search.server.mcp_schemas import IngestResultSchema

    r = IngestResult(doc_id="d1", chunks_created=1, status="ok")
    schema = IngestResultSchema.from_result(r)
    assert schema.code is None
    dumped = schema.model_dump(mode="json")
    assert "code" in dumped, "code key must be present in model_dump output (not excluded)"
    assert dumped["code"] is None, "code=None must serialize as null, not be excluded"


def test_mcp_ingest_result_schema_code_field_set() -> None:
    """IngestResultSchema.from_result() maps code='file_too_large' from IngestResult."""
    from archon_search._types import IngestResult
    from archon_search.server.mcp_schemas import IngestResultSchema

    r = IngestResult(
        doc_id="d1",
        chunks_created=0,
        status="error",
        error="File size 150 MB exceeds the configured limit of 100 MB (`[ingest].max_file_mb`). "
               "Raise the limit in `archon-search.toml` or split the file.",
        code="file_too_large",
    )
    schema = IngestResultSchema.from_result(r)
    assert schema.code == "file_too_large"
    assert schema.status == "error"


def test_mcp_ingest_result_schema_fields_includes_code() -> None:
    """IngestResultSchema model fields include 'code'."""
    from archon_search.server.mcp_schemas import IngestResultSchema

    actual = set(IngestResultSchema.model_fields.keys())
    assert actual == {"doc_id", "source_path", "chunks_created", "status", "error", "warnings", "code"}
    assert "needs_recompute" not in actual


def test_mcp_ingest_result_schema_rejects_invalid_code() -> None:
    """IngestResultSchema raises ValidationError for unknown code values.

    The Literal["file_too_large"] | None type acts as a schema-boundary guard:
    any future IngestResult.code value not yet added to the schema will fail
    loudly at the MCP boundary rather than passing through silently.
    """
    from pydantic import ValidationError

    from archon_search.server.mcp_schemas import IngestResultSchema

    with pytest.raises(ValidationError):
        IngestResultSchema(
            doc_id="d1",
            chunks_created=0,
            status="error",
            code="unknown_code",
        )


# ---------------------------------------------------------------------------
# MCP ingest_file tool — an oversized file is refused
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_ingest_file_too_large_code(tmp_path: Path) -> None:
    """MCP ingest_file with a file over ``[ingest].max_file_mb`` → ``{error, code}``, the pipeline never called."""
    config = SearchConfig()
    config.ingest.max_file_mb = 1
    oversized = tmp_path / "big.pdf"
    oversized.write_bytes(b"x" * (1024 * 1024 + 1))
    pipeline = MagicMock()
    pipeline.ingest_file = AsyncMock()

    app = _make_app(pipeline, config)
    result = await app.tools["ingest_file"](path=str(oversized), collection="col")

    assert result == {"error": IngestError(file_size_mb=2, limit_mb=1).message, "code": "file_too_large"}
    pipeline.ingest_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_mcp_ingest_directory_code_propagates_in_list(tmp_path: Path) -> None:
    """ingest_directory returns list where per-file code='file_too_large' propagates correctly.

    Verifies the list comprehension path in mcp.py serializes each IngestResult
    via IngestResultSchema.from_result(), including the code field.
    """
    from archon_search._types import IngestResult

    ok_result = IngestResult(doc_id="small-file", chunks_created=3, status="ok")
    error_result = IngestResult(
        doc_id="big-file",
        chunks_created=0,
        status="error",
        error="File size 150 MB exceeds the configured limit of 100 MB (`[ingest].max_file_mb`). "
              "Raise the limit in `archon-search.toml` or split the file.",
        code="file_too_large",
    )

    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(return_value=[ok_result, error_result])

    app = _make_app(pipeline)
    result = await app.tools["ingest_directory"](path=str(tmp_path), collection="col")

    assert isinstance(result, list), f"Expected list, got {type(result)}: {result!r}"
    assert len(result) == 2, f"Expected 2 results, got {len(result)}: {result!r}"

    ok_item = result[0]
    assert ok_item.get("status") == "ok"
    assert ok_item.get("code") is None, f"Expected code=None for ok item: {ok_item!r}"

    error_item = result[1]
    assert error_item.get("status") == "error"
    assert error_item.get("code") == "file_too_large", (
        f"Expected code='file_too_large' for oversized item: {error_item!r}"
    )
