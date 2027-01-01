"""MCP tools never echo an internal exception message on the wire.

CLAUDE.md hard invariant: never put ``str(exc)`` in a wire-facing ``error`` (or
``warnings``) field for a caught exception whose message embeds internals. Each test
raises an exception carrying an internal-looking path at the real raise point the
handler wraps (pipeline / store / embedder / parser / def/ref walk / response-schema
construction) and asserts
the path never reaches the MCP wire output, while a presence anchor (error code,
and that the injected raise point was actually hit) keeps the absence check from
passing vacuously.

The KEEP test pins the deliberately user-facing store-busy message.
"""
from __future__ import annotations

import importlib
import io
import json
import logging
import tarfile
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, MagicMock, patch

import fastmcp.server.server
import pytest
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ValidationError

from archon_search import defref_extractor, key_manager
from archon_search import parser as archon_parser
from archon_search._path_safety import IngestPathPolicy
from archon_search._types import PARSE_ERROR_CODE, SearchResult
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.jobs.export_archive import EXPORT_SCHEMA_VERSION
from archon_search.key_manager import (
    BLANK_CURRENT_KEY_DETAIL,
    ENV_VAR,
    ROTATE_KEYS_JSON_FAILED_DETAIL,
    ROTATE_WRITE_FAILED_DETAIL,
    KeyStore,
)
from archon_search.parser import (
    PARSE_FAILED_DETAIL,
    PARSE_FAILED_REASON_TEMPLATE,
    DocumentParser,
)
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
    ExplainPipelineResult,
    ExplainStageError,
    SearchPipeline,
    SearchPipelineResult,
    SearchWithContextResult,
)
from archon_search.server.mcp import (
    _INVALID_EXPLAIN_RESPONSE_DETAIL,
    _INVALID_LIST_COLLECTIONS_RESPONSE_DETAIL,
    _INVALID_SEARCH_RESPONSE_DETAIL,
    INTERNAL_ERROR_DETAIL,
    SCHEMA_VALIDATION_DETAIL,
)
from archon_search.server.mcp_schemas import (
    IngestResultSchema,
    McpSearchResultSchema,
)
from archon_search.services import container as service_container
from archon_search.services.keys_command import INVALID_GRACE_DETAIL
from archon_search.services.keys_service import (
    CREATE_KEY_FAILED_DETAIL,
    REVOKE_KEY_FAILED_DETAIL,
    ROTATE_KEY_FAILED_DETAIL,
)
from archon_search.services.service_error import (
    COLLECTION_BUSY_DETAIL,
    EXPLAIN_FAILED_DETAIL,
    INVALID_SEARCH_FILTERS_DETAIL,
    SEARCH_FAILED_DETAIL,
)
from archon_search.store import StoreBusyError
from tests._collection_lock_stub import with_locked_collection_meta
from tests._docling_stubs import reset_parser_worker_globals  # noqa: F401 — autouse fixture
from tests._fastmcp_stub import stub_collections_store, stub_mcp_tools, stubbed_fastmcp
from tests._internal_error_leak import (
    DEFREF_PARSE_MSG,
    LANCE_MSG,
    LANCE_PATH,
    LEAK_NEEDLE,
    ONNX_MSG,
    assert_logged_with_traceback,
    defref_pipeline,
    hyde_generator,
    metadata_lookup_error,
    mock_pipeline,
    permission_error,
    write_defref_source,
)
from tests._mcp_ingest_state import ingest_app_state

_SCHEMA_ERROR_CODE = "schema_validation_error"
_INTERNAL_ERROR_CODE = "internal_error"
_STORE_BUSY_TIMEOUT_S = 30.0
# The ingest tools refuse a path that is not there before the (mocked) pipeline is reached.
_EXISTING_FILE = str(Path(__file__))
_EXISTING_DIR = str(Path(__file__).parent)


class _ResponseProbe(BaseModel):
    """Stand-in response model: validating an internal source path as ``int`` fails."""

    source_path: int


def _schema_validation_error() -> ValidationError:
    """A real pydantic ValidationError whose ``input_value`` carries the internal path."""
    try:
        _ResponseProbe.model_validate({"source_path": f"{LANCE_PATH}/doc.md"})
    except ValidationError as exc:
        assert LEAK_NEEDLE in str(exc), "precondition: pydantic must echo input_value"
        return exc
    raise AssertionError("precondition: _ResponseProbe must reject a string source_path")


def _mcp_module() -> Any:
    """The live ``archon_search.server.mcp`` (sibling modules pop and reload it)."""
    return importlib.import_module("archon_search.server.mcp")


def _tools(pipeline: MagicMock, *, tool: str | None = None, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("writer", None)
    kwargs.setdefault("app_state", ingest_app_state(pipeline, kwargs.get("config"), ingest_path_policy=IngestPathPolicy()))
    if tool in ("search", "search_with_context", "explain"):
        # These tools are unavailable (``internal_error``) on an app built without a configuration.
        kwargs.setdefault("config", SearchConfig())
    if tool == "explain":
        # explain embeds with the service's global embedder; a bare mock's ``embed_one`` is not awaitable.
        pipeline.global_embedder.embed_one = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
    return stub_mcp_tools(pipeline, "default", **kwargs)


async def _wire(tools: dict[str, Any], tool_name: str, /, **kwargs: Any) -> tuple[Any, str]:
    """Call a tool and return ``(result, wire_text)`` as FastMCP would serialise it.

    An exception escaping the tool is rendered the way an unmasked FastMCP does
    (``mask_error_details=False``, ``fastmcp/server/server.py``): ``"Error calling tool
    {name!r}: {e}"``. ``create_app`` turns masking on, but these tests do not rely on
    it — a re-raise still counts as a leak, not an escape hatch.
    """
    try:
        result = await tools[tool_name](**kwargs)
    except Exception as exc:  # noqa: BLE001 — the test probes error handling: any exception escaping a tool is captured to inspect its wire text
        return exc, f"Error calling tool {tool_name!r}: {exc}"
    return result, json.dumps(result, default=str)


def _graph_config() -> SearchConfig:
    config = SearchConfig()
    config.graph.enabled = True
    return config


def _search_result() -> SearchResult:
    return SearchResult(
        doc_id="a" * 64,
        chunk_id="a" * 64 + "-000001",
        text="chunk text",
        score=0.9,
        source_path=f"{LANCE_PATH}/doc.md",
    )


def _assert_error_without_leak(result: Any, wire: str, code: str, detail: str) -> None:
    assert isinstance(result, dict), f"tool must return an error dict, got {wire!r}"
    assert result.get("code") == code, wire
    assert result.get("error") == detail, wire
    assert LEAK_NEEDLE not in wire, f"internal path leaked onto the MCP wire: {wire!r}"


# The tools that record an ``internal_error`` telemetry entry on failure; the others have no telemetry.
_TELEMETRY_TOOLS = frozenset({"search", "search_with_context", "explain"})


def _assert_internal_error_enqueued(writer: MagicMock, tool: str) -> None:
    writer.enqueue.assert_called_once()
    entry = writer.enqueue.call_args.args[0]
    assert (entry.endpoint, entry.status, entry.error_kind) == (tool, _INTERNAL_ERROR_CODE, "other")


# ---------------------------------------------------------------------------
# A — catch-all ``except Exception`` -> code internal_error
# ---------------------------------------------------------------------------

class _CatchAllCase(NamedTuple):
    id: str
    tool: str
    kwargs: dict[str, Any]
    raiser_attr: str  # pipeline attribute that raises; a ``store.`` prefix means ``pipeline.store``
    needs_graph: bool
    detail: str


_DOC_ID = "a" * 64

_CATCH_ALL_CASES: list[_CatchAllCase] = [
    # search / search_with_context / explain answer their own fixed text, not INTERNAL_ERROR_DETAIL.
    _CatchAllCase("search-multi", "search", {"query": "q", "collections": ["a", "b"]}, "search_many", False,
                  SEARCH_FAILED_DETAIL),
    _CatchAllCase("search", "search", {"query": "q", "collection": "col"}, "search", False, SEARCH_FAILED_DETAIL),
    _CatchAllCase("search_with_context", "search_with_context", {"query": "q", "collection": "col"},
                  "search_with_context", False, SEARCH_FAILED_DETAIL),
    _CatchAllCase("explain-multi", "explain", {"query": "q", "collections": ["a", "b"]}, "explain", False,
                  EXPLAIN_FAILED_DETAIL),
    _CatchAllCase("explain", "explain", {"query": "q", "collection": "col"}, "explain", False, EXPLAIN_FAILED_DETAIL),
    _CatchAllCase("ingest_file", "ingest_file", {"path": _EXISTING_FILE, "collection": "col"}, "ingest_file", False,
                  INTERNAL_ERROR_DETAIL),
    _CatchAllCase("ingest_directory", "ingest_directory", {"path": _EXISTING_DIR, "collection": "col"}, "ingest_directory",
                  False, INTERNAL_ERROR_DETAIL),
    _CatchAllCase("list_documents", "list_documents", {"collection": "col"}, "store.list_documents", True,
                  INTERNAL_ERROR_DETAIL),
    _CatchAllCase("list_expiring_documents", "list_expiring_documents", {"collection": "col"},
                  "store.list_expiring_documents", True, INTERNAL_ERROR_DETAIL),
    _CatchAllCase("delete_document", "delete_document", {"doc_id": _DOC_ID, "collection": "col"}, "delete_document",
                  False, INTERNAL_ERROR_DETAIL),
    _CatchAllCase("update_collection", "update_collection", {"collection_name": "col", "default_ttl_seconds": 5},
                  "store.update_collection_meta", False, INTERNAL_ERROR_DETAIL),
    _CatchAllCase("get_graph", "get_graph", {"collection": "col"}, "get_collection_meta", True, INTERNAL_ERROR_DETAIL),
    _CatchAllCase("get_graph_cross_collection", "get_graph_cross_collection", {"collections": ["a", "b"]},
                  "get_collection_meta", True, INTERNAL_ERROR_DETAIL),
    _CatchAllCase("graph_impact", "graph_impact", {"collection": "col", "symbol": "f"}, "get_collection_meta", True,
                  INTERNAL_ERROR_DETAIL),
]


@pytest.mark.parametrize("case", _CATCH_ALL_CASES, ids=[c.id for c in _CATCH_ALL_CASES])
async def test_catch_all_internal_error_does_not_echo_exception(
    case: _CatchAllCase, caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = mock_pipeline()
    raiser = AsyncMock(side_effect=RuntimeError(LANCE_MSG))
    if case.tool in ("list_documents", "list_expiring_documents", "delete_document"):
        _setup_detail(pipeline)  # the chunk table is reached only for a stored collection
    if case.tool == "update_collection":
        _setup_update_collection(pipeline)  # the row is written only when it is stored
    owner = pipeline.store if case.raiser_attr.startswith("store.") else pipeline
    setattr(owner, case.raiser_attr.removeprefix("store."), raiser)
    extra: dict[str, Any] = {"config": _graph_config(), "graph_store": MagicMock()} if case.needs_graph else {}
    writer = MagicMock()

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(pipeline, tool=case.tool, writer=writer, **extra), case.tool, **case.kwargs)

    raiser.assert_awaited()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, case.detail)
    assert_logged_with_traceback(caplog, LANCE_MSG)
    if case.tool in _TELEMETRY_TOOLS:
        _assert_internal_error_enqueued(writer, case.tool)
    else:
        # A tool that starts recording telemetry must join _TELEMETRY_TOOLS (and its assertions).
        writer.enqueue.assert_not_called()


async def test_list_collections_metadata_read_error_does_not_echo_store_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = mock_pipeline()
    raiser = AsyncMock(side_effect=RuntimeError(LANCE_MSG))
    pipeline.store.get_all_collections_meta = raiser

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(pipeline), "list_collections")

    raiser.assert_awaited_once()
    _assert_error_without_leak(result, wire, METADATA_STORE_UNAVAILABLE_CODE, METADATA_STORE_UNAVAILABLE_DETAIL)
    assert_logged_with_traceback(caplog, LANCE_MSG)


async def test_list_collections_unexpected_error_does_not_echo_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = mock_pipeline()
    pipeline.store.get_all_collections_meta = AsyncMock(return_value=[])
    raiser = MagicMock(side_effect=RuntimeError(LANCE_MSG))

    with patch("archon_search.services.collections_service.configured_collection_paths", raiser), \
            caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(pipeline, config=SearchConfig()), "list_collections")

    raiser.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, INTERNAL_ERROR_DETAIL)
    assert_logged_with_traceback(caplog, LANCE_MSG)


async def test_get_collection_meta_metadata_read_error_does_not_echo_store_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = mock_pipeline()
    raiser = AsyncMock(side_effect=RuntimeError(LANCE_MSG))
    pipeline.store.get_collection_meta = raiser

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(pipeline), "get_collection_meta", name="col")

    raiser.assert_awaited_once()
    _assert_error_without_leak(result, wire, METADATA_STORE_UNAVAILABLE_CODE, METADATA_STORE_UNAVAILABLE_DETAIL)
    assert_logged_with_traceback(caplog, LANCE_MSG)


async def test_get_collection_meta_unexpected_error_does_not_echo_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = mock_pipeline()
    raiser = MagicMock(side_effect=RuntimeError(LANCE_MSG))

    with patch("archon_search.services.collections_service.configured_collection_paths", raiser), \
            caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(pipeline, config=SearchConfig()), "get_collection_meta", name="col")

    raiser.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, INTERNAL_ERROR_DETAIL)
    assert_logged_with_traceback(caplog, LANCE_MSG)


# ---------------------------------------------------------------------------
# A2 — explain's ExplainStageError -> "<stage> error: <ExceptionType>", code internal_error
# ---------------------------------------------------------------------------

_EXPLAIN_TARGETS: list[tuple[str, dict[str, Any]]] = [
    ("explain-multi", {"collections": ["a", "b"]}),
    ("explain", {"collection": "col"}),
]


def _store_stage_error() -> ExplainStageError:
    """Wrapped the way the pipeline does, so ``original`` carries a real traceback."""
    try:
        raise RuntimeError(LANCE_MSG)
    except RuntimeError as exc:
        return ExplainStageError("store", exc)


@pytest.mark.parametrize("target", [k for _, k in _EXPLAIN_TARGETS], ids=[i for i, _ in _EXPLAIN_TARGETS])
async def test_explain_stage_error_answers_stage_and_type_only(
    target: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = mock_pipeline()
    raiser = AsyncMock(side_effect=_store_stage_error())
    pipeline.explain = raiser
    writer = MagicMock()

    with caplog.at_level(logging.WARNING):
        result, wire = await _wire(_tools(pipeline, tool="explain", writer=writer), "explain", query="q", **target)

    raiser.assert_awaited_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, "store error: RuntimeError")
    assert_logged_with_traceback(caplog, LANCE_MSG)
    _assert_internal_error_enqueued(writer, "explain")


# ---------------------------------------------------------------------------
# A3 — the fan-out's MetadataLookupError -> the fixed metadata_store_error answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("tool", "pipeline_method"), [("search", "search_many"), ("explain", "explain")])
async def test_multi_collection_metadata_lookup_error_does_not_echo_store_error(
    tool: str, pipeline_method: str, caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = mock_pipeline()
    raiser = AsyncMock(side_effect=metadata_lookup_error())
    setattr(pipeline, pipeline_method, raiser)

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(pipeline, tool=tool), tool, query="q", collections=["a", "b"])

    raiser.assert_awaited_once()
    _assert_error_without_leak(result, wire, METADATA_STORE_UNAVAILABLE_CODE, METADATA_STORE_UNAVAILABLE_DETAIL)
    assert_logged_with_traceback(caplog, LANCE_MSG)


# ---------------------------------------------------------------------------
# B — server-built response-schema ValidationError -> code schema_validation_error
# ---------------------------------------------------------------------------


def _patch_from_result(cls: type) -> Callable[[], Any]:
    return lambda: patch.object(cls, "from_result", MagicMock(side_effect=_schema_validation_error()))


def _setup_search(pipeline: MagicMock) -> None:
    pipeline.search = AsyncMock(return_value=SearchPipelineResult(results=[_search_result()], acl_filtered=False))


def _setup_search_many(pipeline: MagicMock) -> None:
    pipeline.search_many = AsyncMock(
        return_value=SearchPipelineResult(results=[_search_result()], acl_filtered=False)
    )


def _setup_search_with_context(pipeline: MagicMock) -> None:
    pipeline.search_with_context = AsyncMock(
        return_value=SearchWithContextResult(
            results=[{"result": _search_result(), "context_before": [], "context_after": []}],
            pipeline_result=SearchPipelineResult(results=[], acl_filtered=False),
        )
    )


def _setup_explain(pipeline: MagicMock) -> None:
    pipeline.explain = AsyncMock(
        return_value=ExplainPipelineResult(top_results=[], near_misses=[], acl_filtered=False)
    )


def _setup_collections_store(pipeline: MagicMock) -> None:
    stub_collections_store(pipeline, CollectionMeta(name="col", namespace="default"))


def _setup_detail(pipeline: MagicMock) -> None:
    pipeline.store.get_collection_meta = AsyncMock(return_value=CollectionMeta(name="col", namespace="default"))


def _setup_documents(pipeline: MagicMock) -> None:
    _setup_detail(pipeline)
    pipeline.store.list_documents = AsyncMock(return_value=[])


def _setup_expiring(pipeline: MagicMock) -> None:
    _setup_detail(pipeline)
    pipeline.store.list_expiring_documents = AsyncMock(return_value=[])


def _setup_delete(pipeline: MagicMock) -> None:
    _setup_detail(pipeline)
    pipeline.delete_document = AsyncMock(return_value=1)


def _setup_ingest_file(pipeline: MagicMock) -> None:
    pipeline.ingest_file = AsyncMock(return_value=MagicMock())


def _setup_ingest_directory(pipeline: MagicMock) -> None:
    pipeline.ingest_directory = AsyncMock(return_value=[MagicMock()])


def _setup_update_collection(pipeline: MagicMock) -> None:
    pipeline.store.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default", active_embedding_model="m")
    )
    pipeline.store.update_collection_meta = AsyncMock()
    with_locked_collection_meta(pipeline.store)


class _SchemaCase(NamedTuple):
    id: str
    tool: str
    kwargs: dict[str, Any]
    setup: Callable[[MagicMock], None]
    patcher: Callable[[], Any]  # patches the response-schema construction to raise
    detail: str = SCHEMA_VALIDATION_DETAIL


def _patch_explain_response() -> Any:
    return patch.object(_mcp_module(), "render_explain_outcome", MagicMock(side_effect=_schema_validation_error()))


_SCHEMA_CASES: list[_SchemaCase] = [
    _SchemaCase("search-multi", "search", {"query": "q", "collections": ["a", "b"]}, _setup_search_many,
                _patch_from_result(McpSearchResultSchema), _INVALID_SEARCH_RESPONSE_DETAIL),
    _SchemaCase("search", "search", {"query": "q", "collection": "col"}, _setup_search,
                _patch_from_result(McpSearchResultSchema), _INVALID_SEARCH_RESPONSE_DETAIL),
    _SchemaCase("search_with_context", "search_with_context", {"query": "q", "collection": "col"},
                _setup_search_with_context, _patch_from_result(McpSearchResultSchema),
                _INVALID_SEARCH_RESPONSE_DETAIL),
    _SchemaCase("explain-multi", "explain", {"query": "q", "collections": ["a", "b"]}, _setup_explain,
                _patch_explain_response, _INVALID_EXPLAIN_RESPONSE_DETAIL),
    _SchemaCase("explain", "explain", {"query": "q", "collection": "col"}, _setup_explain, _patch_explain_response,
                _INVALID_EXPLAIN_RESPONSE_DETAIL),
    _SchemaCase("ingest_file", "ingest_file", {"path": _EXISTING_FILE, "collection": "col"}, _setup_ingest_file,
                _patch_from_result(IngestResultSchema)),
    _SchemaCase("ingest_directory", "ingest_directory", {"path": _EXISTING_DIR, "collection": "col"},
                _setup_ingest_directory, _patch_from_result(IngestResultSchema)),
    _SchemaCase("list_collections", "list_collections", {}, _setup_collections_store,
                lambda: patch.object(_mcp_module(), "render_collection_summary",
                                     MagicMock(side_effect=_schema_validation_error())),
                _INVALID_LIST_COLLECTIONS_RESPONSE_DETAIL),
    _SchemaCase("get_collection_meta", "get_collection_meta", {"name": "col"}, _setup_detail,
                lambda: patch.object(_mcp_module(), "render_collection_detail",
                                     MagicMock(side_effect=_schema_validation_error()))),
    _SchemaCase("list_documents", "list_documents", {"collection": "col"}, _setup_documents,
                lambda: patch.object(_mcp_module(), "render_documents_list_outcome",
                                     MagicMock(side_effect=_schema_validation_error()))),
    _SchemaCase("list_expiring_documents", "list_expiring_documents", {"collection": "col"}, _setup_expiring,
                lambda: patch.object(_mcp_module(), "render_documents_expiring_outcome",
                                     MagicMock(side_effect=_schema_validation_error()))),
    _SchemaCase("delete_document", "delete_document", {"doc_id": _DOC_ID, "collection": "col"}, _setup_delete,
                lambda: patch.object(_mcp_module(), "DocumentDeleteResponse",
                                     MagicMock(side_effect=_schema_validation_error()))),
    _SchemaCase("update_collection", "update_collection",
                {"collection_name": "col", "default_ttl_seconds": 5}, _setup_update_collection,
                lambda: patch.object(_mcp_module(), "render_collection_detail",
                                     MagicMock(side_effect=_schema_validation_error()))),
]


@pytest.mark.parametrize("case", _SCHEMA_CASES, ids=[c.id for c in _SCHEMA_CASES])
async def test_schema_validation_error_does_not_echo_input_value(
    case: _SchemaCase, caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = mock_pipeline()
    case.setup(pipeline)
    with case.patcher() as hook, caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(pipeline, tool=case.tool), case.tool, **case.kwargs)

    assert hook.called, "the response-schema construction must have been reached"
    _assert_error_without_leak(result, wire, _SCHEMA_ERROR_CODE, case.detail)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)


# ---------------------------------------------------------------------------
# B2 — a filter argument the SearchFilters model rejects -> code validation_error
# ---------------------------------------------------------------------------

# The rejected value is caller input; the ValidationError text would echo it back verbatim.
_BAD_FILTER_VALUE = "not-a-date-" + LEAK_NEEDLE

_FILTER_CASES: list[tuple[str, str, dict[str, Any]]] = [
    ("search-multi", "search", {"query": "q", "collections": ["a", "b"]}),
    ("search", "search", {"query": "q", "collection": "col"}),
    ("search_with_context", "search_with_context", {"query": "q", "collection": "col"}),
]


@pytest.mark.parametrize(("tool", "kwargs"), [(t, k) for _, t, k in _FILTER_CASES], ids=[i for i, _, _ in _FILTER_CASES])
async def test_filter_validation_error_does_not_echo_input_value(tool: str, kwargs: dict[str, Any]) -> None:
    pipeline = mock_pipeline()
    _setup_search(pipeline)
    _setup_search_many(pipeline)
    _setup_search_with_context(pipeline)

    result, wire = await _wire(_tools(pipeline, tool=tool), tool, indexed_after=_BAD_FILTER_VALUE, **kwargs)

    _assert_error_without_leak(result, wire, "validation_error", INVALID_SEARCH_FILTERS_DETAIL)
    pipeline.search.assert_not_awaited()
    pipeline.search_many.assert_not_awaited()
    pipeline.search_with_context.assert_not_awaited()


# ---------------------------------------------------------------------------
# C — a HyDE failure -> code internal_error
# ---------------------------------------------------------------------------


def _hyde_config() -> SearchConfig:
    config = SearchConfig()
    config.hyde.enabled = True
    return config


def _hyde_pipeline() -> MagicMock:
    pipeline = mock_pipeline()
    _setup_search(pipeline)
    _setup_search_with_context(pipeline)
    _setup_explain(pipeline)
    return pipeline


# Each tool answers like its REST counterpart's HyDE catch-all (/search, /explain).
_HYDE_TOOLS: list[tuple[str, str]] = [
    ("search", SEARCH_FAILED_DETAIL),
    ("search_with_context", SEARCH_FAILED_DETAIL),
    ("explain", EXPLAIN_FAILED_DETAIL),
]


@pytest.mark.parametrize(("tool", "detail"), _HYDE_TOOLS, ids=[t for t, _ in _HYDE_TOOLS])
async def test_hyde_runtime_error_does_not_echo_embedder_failure(
    tool: str, detail: str, caplog: pytest.LogCaptureFixture
) -> None:
    config = _hyde_config()
    generator, embed_one = hyde_generator(config.hyde, RuntimeError(ONNX_MSG))
    writer = MagicMock()

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(
            _tools(_hyde_pipeline(), config=config, hyde_generator=generator, writer=writer),
            tool, query="q", collection="col", hyde=True,
        )

    embed_one.assert_awaited()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, detail)
    assert_logged_with_traceback(caplog, ONNX_MSG)
    _assert_internal_error_enqueued(writer, tool)


@pytest.mark.parametrize(("tool", "detail"), _HYDE_TOOLS, ids=[t for t, _ in _HYDE_TOOLS])
async def test_hyde_runtime_error_with_failing_telemetry_still_answers_sanitized_error(
    tool: str, detail: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A telemetry enqueue failure inside the HyDE failure branch never replaces the coded error."""
    config = _hyde_config()
    generator, embed_one = hyde_generator(config.hyde, RuntimeError(ONNX_MSG))
    writer = MagicMock()
    writer.enqueue.side_effect = RuntimeError(f"telemetry queue at {LEAK_NEEDLE}/telemetry.jsonl is full")

    with caplog.at_level(logging.WARNING):
        result, wire = await _wire(
            _tools(_hyde_pipeline(), config=config, hyde_generator=generator, writer=writer),
            tool, query="q", collection="col", hyde=True,
        )

    embed_one.assert_awaited()
    writer.enqueue.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, detail)
    # All three record through their service, whose shared enqueue helper logs the warning.
    assert "telemetry enqueue failed: RuntimeError" in caplog.text


# ---------------------------------------------------------------------------
# E — key-management tools: an OSError echoes the key-file path
# ---------------------------------------------------------------------------


def _key_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> KeyStore:
    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(tmp_path))
    monkeypatch.delenv(ENV_VAR, raising=False)
    return KeyStore(path=tmp_path / "keys.json")


async def test_rotate_key_write_failure_does_not_echo_key_file_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key_store = _key_store(tmp_path, monkeypatch)
    write = MagicMock(side_effect=permission_error(".search.env"))
    monkeypatch.setattr(key_manager, "atomic_write_bytes", write)
    tools = _tools(mock_pipeline(), key_store=key_store)
    # The real loader would auto-generate the current key through the patched writer too.
    read = MagicMock(return_value=("aa" * 32, "file"))

    with patch.object(service_container, "load_or_generate_key", read), caplog.at_level(logging.ERROR):
        result, wire = await _wire(tools, "rotate_key", grace_seconds=None)

    write.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, ROTATE_WRITE_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)


async def test_rotate_key_current_key_read_failure_does_not_echo_key_file_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key_store = _key_store(tmp_path, monkeypatch)
    read = MagicMock(side_effect=permission_error(".search.env"))
    tools = _tools(mock_pipeline(), key_store=key_store)

    with patch.object(service_container, "load_or_generate_key", read), caplog.at_level(logging.ERROR):
        result, wire = await _wire(tools, "rotate_key", grace_seconds=None)

    read.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, ROTATE_KEY_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)
    assert "Failed to rotate the default key" in caplog.text


async def test_rotate_key_unexpected_failure_after_the_key_read_logs_a_neutral_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The catch-all covers every rotation step, so its log line must not blame the key read (C5-B-2)."""
    key_store = _key_store(tmp_path, monkeypatch)
    verify = AsyncMock(side_effect=RuntimeError(f"unexpected {LEAK_NEEDLE}"))
    monkeypatch.setattr(key_store, "verify_readable", verify)
    read = MagicMock(return_value=("aa" * 32, "file"))
    tools = _tools(mock_pipeline(), key_store=key_store)

    with patch.object(service_container, "load_or_generate_key", read), caplog.at_level(logging.ERROR):
        result, wire = await _wire(tools, "rotate_key", grace_seconds=None)

    read.assert_called_once()
    verify.assert_awaited_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, ROTATE_KEY_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)
    assert "Failed to rotate the default key" in caplog.text
    assert "could not read the current default key" not in caplog.text


async def test_rotate_key_keys_json_failure_does_not_echo_key_file_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key_store = _key_store(tmp_path, monkeypatch)
    rotate = AsyncMock(side_effect=permission_error("keys.json"))
    monkeypatch.setattr(key_store, "record_rotation", rotate)

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(mock_pipeline(), key_store=key_store), "rotate_key", grace_seconds=None)

    rotate.assert_awaited_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, ROTATE_KEYS_JSON_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, "Permission denied")


async def test_rotate_key_keys_json_validation_error_does_not_echo_input_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A pydantic ValidationError is a ValueError, but only KeyRotationInputError text is curated."""
    key_store = _key_store(tmp_path, monkeypatch)
    rotate = AsyncMock(side_effect=_schema_validation_error())
    monkeypatch.setattr(key_store, "record_rotation", rotate)

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(mock_pipeline(), key_store=key_store), "rotate_key", grace_seconds=None)

    rotate.assert_awaited_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, ROTATE_KEYS_JSON_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)


async def test_rotate_key_invalid_input_is_rejected_before_writing_the_key_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A blank server-held default key is a server fault: internal_error, before .search.env is written."""
    key_store = _key_store(tmp_path, monkeypatch)
    write = MagicMock()
    monkeypatch.setattr(key_manager, "atomic_write_bytes", write)
    rotate = AsyncMock()
    monkeypatch.setattr(key_store, "record_rotation", rotate)
    read = MagicMock(return_value=("   ", "file"))  # a blank current default key
    tools = _tools(mock_pipeline(), key_store=key_store)

    with patch.object(service_container, "load_or_generate_key", read), caplog.at_level(logging.ERROR):
        result, _ = await _wire(tools, "rotate_key", grace_seconds=None)

    read.assert_called_once()
    assert result == {"error": BLANK_CURRENT_KEY_DETAIL, "code": _INTERNAL_ERROR_CODE}
    write.assert_not_called()
    rotate.assert_not_awaited()
    assert "rotate: rejected before writing .search.env: current_token must not be empty" in caplog.text


async def test_rotate_key_out_of_range_grace_is_rejected_before_the_current_key_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """load_or_generate_key may create .search.env: an invalid grace_seconds must fail before it runs."""
    key_store = _key_store(tmp_path, monkeypatch)
    write = MagicMock()
    monkeypatch.setattr(key_manager, "atomic_write_bytes", write)
    read = MagicMock(return_value=("aa" * 32, "file"))
    tools = _tools(mock_pipeline(), key_store=key_store)

    with patch.object(service_container, "load_or_generate_key", read):
        result, _ = await _wire(tools, "rotate_key", grace_seconds=-1)

    assert result == {"error": INVALID_GRACE_DETAIL, "code": "validation_error"}
    read.assert_not_called()
    write.assert_not_called()


async def test_rotate_key_bad_key_file_env_answers_the_fixed_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key_store = _key_store(tmp_path, monkeypatch)
    bad_key_file = f"relative{LEAK_NEEDLE}/.search.env"
    monkeypatch.setenv("ARCHON_SEARCH_KEY_FILE", bad_key_file)
    tools = _tools(mock_pipeline(), key_store=key_store)

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(tools, "rotate_key", grace_seconds=None)

    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, ROTATE_WRITE_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, bad_key_file)
    assert await key_store.active_keys() == [], "nothing was rotated"


async def test_rotate_key_keys_json_failure_after_the_key_file_write_is_an_incomplete_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Past the pre-write validation, .search.env already holds the new key: never claim nothing changed."""
    key_store = _key_store(tmp_path, monkeypatch)
    rotate = AsyncMock(side_effect=permission_error("keys.json"))
    monkeypatch.setattr(key_store, "record_rotation", rotate)

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(mock_pipeline(), key_store=key_store), "rotate_key", grace_seconds=None)

    rotate.assert_awaited_once()
    new_token = rotate.call_args.kwargs["new_token"]
    assert new_token in (tmp_path / ".search.env").read_text(), "precondition: the new key was written first"
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, ROTATE_KEYS_JSON_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)


_KEY_DIR_BLOCKER = "a regular file where the key file's directory belongs"


async def test_rotate_key_file_dir_creation_failure_does_not_echo_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key_store = _key_store(tmp_path, monkeypatch)
    key_dir = tmp_path / "not-a-dir"
    key_dir.write_text(_KEY_DIR_BLOCKER)
    monkeypatch.setenv("ARCHON_SEARCH_KEY_FILE", str(key_dir / ".search.env"))
    rotate = AsyncMock()
    monkeypatch.setattr(key_store, "record_rotation", rotate)
    tools = _tools(mock_pipeline(), key_store=key_store)
    # The real loader would read the patched key file too; the current key is not under test.
    read = MagicMock(return_value=("aa" * 32, "file"))

    with patch.object(service_container, "load_or_generate_key", read), caplog.at_level(logging.ERROR):
        result, wire = await _wire(tools, "rotate_key", grace_seconds=None)

    read.assert_called_once()
    rotate.assert_not_awaited()
    assert result == {"error": ROTATE_WRITE_FAILED_DETAIL, "code": _INTERNAL_ERROR_CODE}
    assert str(tmp_path) not in wire, f"internal path leaked into the response: {wire!r}"
    assert_logged_with_traceback(caplog, str(key_dir))
    assert key_dir.read_text() == _KEY_DIR_BLOCKER, "the blocking regular file must be left untouched"


async def test_revoke_key_write_failure_does_not_echo_key_file_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key_store = _key_store(tmp_path, monkeypatch)
    created = await key_store.create(ns="default", label=None, expires_at=None)
    write = MagicMock(side_effect=permission_error("keys.json"))
    monkeypatch.setattr(key_manager, "atomic_write_bytes", write)

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(mock_pipeline(), key_store=key_store), "revoke_key", key_id=created.id)

    write.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, REVOKE_KEY_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)


async def test_create_key_write_failure_does_not_echo_key_file_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key_store = _key_store(tmp_path, monkeypatch)
    write = MagicMock(side_effect=permission_error("keys.json"))
    monkeypatch.setattr(key_manager, "atomic_write_bytes", write)

    with caplog.at_level(logging.ERROR):
        result, wire = await _wire(_tools(mock_pipeline(), key_store=key_store), "create_key", namespace="default")

    write.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, CREATE_KEY_FAILED_DETAIL)
    assert_logged_with_traceback(caplog, "Permission denied")


# ---------------------------------------------------------------------------
# H — export_collection / import_collection: collection lookup and job creation
# ---------------------------------------------------------------------------


def _import_archive(tmp_path: Path, embedding_model: str) -> Path:
    """A minimal archive that passes every import_collection check before the collection lookup.

    It sits in the caller's own export directory (``<data_dir>/exports/default/``) and names that namespace.
    """
    manifest = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "collection": "col",
        "namespace": "default",
        "exported_at": "2024-01-01T00:00:00+00:00",
        "doc_count": 0,
        "active_embedding_model": embedding_model,
    }
    archive_path = tmp_path / "exports" / "default" / "import.tar.gz"
    archive_path.parent.mkdir(parents=True)
    with tarfile.open(archive_path, "w:gz") as tf:
        for name, payload in (("manifest.json", json.dumps(manifest).encode()), ("documents.jsonl", b"")):
            info = tarfile.TarInfo(name=name)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
    return archive_path


class _BulkCase(NamedTuple):
    tool: str
    create_method: str  # the JobStore method that enqueues the job
    existing_meta: Any  # get_collection_meta result that lets the tool reach job creation


_BULK_CASES: list[_BulkCase] = [
    _BulkCase("export_collection", "create_export", CollectionMeta(name="col", namespace="default")),
    _BulkCase("import_collection", "create_import", None),
]


def _bulk_kwargs(tool: str, tmp_path: Path, config: SearchConfig) -> dict[str, Any]:
    if tool == "export_collection":
        return {"collection": "col"}
    return {"collection": "col", "path": str(_import_archive(tmp_path, config.embedding_model))}


async def _call_bulk_tool(case: _BulkCase, tmp_path: Path, pipeline: MagicMock, job_store: MagicMock) -> tuple[Any, str]:
    config = SearchConfig()
    tools = _tools(pipeline, config=config, job_store=job_store)
    with patch.object(_mcp_module(), "get_data_dir", return_value=tmp_path):
        return await _wire(tools, case.tool, **_bulk_kwargs(case.tool, tmp_path, config))


@pytest.mark.parametrize("case", _BULK_CASES, ids=[c.tool for c in _BULK_CASES])
async def test_bulk_job_collection_lookup_failure_does_not_echo_store_error(
    case: _BulkCase, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = mock_pipeline()
    lookup = AsyncMock(side_effect=RuntimeError(LANCE_MSG))
    pipeline.store.get_collection_meta = lookup

    with caplog.at_level(logging.ERROR):
        result, wire = await _call_bulk_tool(case, tmp_path, pipeline, MagicMock())

    lookup.assert_awaited_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, INTERNAL_ERROR_DETAIL)
    assert_logged_with_traceback(caplog, LANCE_MSG)


@pytest.mark.parametrize("case", _BULK_CASES, ids=[c.tool for c in _BULK_CASES])
async def test_bulk_job_creation_failure_does_not_echo_job_store_error(
    case: _BulkCase, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = mock_pipeline()
    pipeline.store.get_collection_meta = AsyncMock(return_value=case.existing_meta)
    job_store = MagicMock()
    create = MagicMock(side_effect=permission_error("jobs.json"))
    setattr(job_store, case.create_method, create)

    with caplog.at_level(logging.ERROR):
        result, wire = await _call_bulk_tool(case, tmp_path, pipeline, job_store)

    create.assert_called_once()
    _assert_error_without_leak(result, wire, _INTERNAL_ERROR_CODE, INTERNAL_ERROR_DETAIL)
    assert_logged_with_traceback(caplog, LEAK_NEEDLE)


# ---------------------------------------------------------------------------
# I — an exception escaping every tool handler is masked by FastMCP itself
# ---------------------------------------------------------------------------


async def test_fastmcp_masks_an_exception_escaping_a_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``list_keys`` has no catch-all, so its exception reaches FastMCP's own handler."""
    key_store = _key_store(tmp_path, monkeypatch)
    list_keys = AsyncMock(side_effect=permission_error("keys.json"))
    monkeypatch.setattr(key_store, "list_keys", list_keys)
    module = _mcp_module()
    # Sibling modules can leave a stub FastMCP on the module; build with the real server class.
    with patch.object(module, "FastMCP", fastmcp.server.server.FastMCP):
        app = module.create_app(mock_pipeline(), "default", writer=None, key_store=key_store)

    with pytest.raises(ToolError) as excinfo:
        await app.call_tool("list_keys", {})

    list_keys.assert_awaited_once()
    assert str(excinfo.value) == "Error calling tool 'list_keys'"
    assert LEAK_NEEDLE not in str(excinfo.value), f"internal path leaked onto the MCP wire: {excinfo.value!s}"


def test_create_app_turns_fastmcp_error_masking_on() -> None:
    module = _mcp_module()
    with stubbed_fastmcp():
        app = module.create_app(mock_pipeline(), "default", writer=None)

    assert app.init_kwargs.get("mask_error_details") is True, app.init_kwargs


# ---------------------------------------------------------------------------
# KEEP — deliberately user-facing messages still pass through unchanged
# ---------------------------------------------------------------------------


async def test_keep_store_busy_message_reaches_store_busy() -> None:
    pipeline = mock_pipeline()
    pipeline.ingest_file = AsyncMock(side_effect=StoreBusyError(_STORE_BUSY_TIMEOUT_S))

    result, wire = await _wire(_tools(pipeline), "ingest_file", path=_EXISTING_FILE, collection="col")

    assert isinstance(result, dict) and result.get("code") == "store_busy", wire
    assert result["error"] == COLLECTION_BUSY_DETAIL


# ---------------------------------------------------------------------------
# ingest_file — IngestResult.error and IngestResult.warnings are copied verbatim onto
# the wire (IngestResultSchema.from_result, server/mcp_schemas.py), so neither may carry
# a parser library's message or a parse worker's failure payload.
# ---------------------------------------------------------------------------

# What a docling / RapidOCR failure looks like: it names a model file under the data dir.
_PARSER_LIBRARY_MSG = (
    "ConversionError: RapidOCR detection model failed to load from "
    f"{LEAK_NEEDLE}/.archon-search/models/rapidocr/ch_PP-OCRv4_det_infer.onnx"
)
_PDF_NAME = "report.pdf"
_PDF_BYTES = b"%PDF-1.7"


def _real_parse_pipeline() -> SearchPipeline:
    """A real SearchPipeline + DocumentParser: a parse failure returns before any store write.

    ``ingest_directory`` reads the collection's default TTL first, so that read answers "no meta".
    """
    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=None)
    store.assert_collection_access = AsyncMock()
    store.assert_collection_creatable = AsyncMock()
    return SearchPipeline(
        store=store,
        embedder=MagicMock(),
        reranker=None,
        chunker=MagicMock(),
        parser=DocumentParser(),
        top_k_retrieve=10,
        top_k_return=5,
    )


def _write_pdf(directory: Path) -> Path:
    document = directory / _PDF_NAME
    document.write_bytes(_PDF_BYTES)
    return document


async def _ingest_pdf(tmp_path: Path) -> tuple[Any, str, Path]:
    document = _write_pdf(tmp_path)
    pipeline = mock_pipeline()
    pipeline.ingest_file = _real_parse_pipeline().ingest_file
    result, wire = await _wire(_tools(pipeline), "ingest_file", path=str(document), collection="col")
    return result, wire, document


def _assert_parse_error_without_leak(result: Any, wire: str, document: Path) -> None:
    assert isinstance(result, dict), wire
    assert (result.get("status"), result.get("code")) == ("error", PARSE_ERROR_CODE), wire
    assert result.get("source_path") == str(document.resolve()), wire
    expected = PARSE_FAILED_REASON_TEMPLATE.format(reason=PARSE_FAILED_DETAIL)
    assert result.get("error") == expected, f"a parse failure must still say what failed: {wire!r}"
    assert LEAK_NEEDLE not in wire, f"parser failure text leaked onto the MCP wire: {wire!r}"


async def test_ingest_file_parse_error_does_not_echo_parser_library_message(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    converter = MagicMock(side_effect=RuntimeError(_PARSER_LIBRARY_MSG))

    with patch.object(DocumentParser, "_parse_pdf", converter), caplog.at_level(logging.WARNING):
        result, wire, document = await _ingest_pdf(tmp_path)

    converter.assert_called_once()
    _assert_parse_error_without_leak(result, wire, document)
    assert_logged_with_traceback(caplog, _PARSER_LIBRARY_MSG)


async def test_ingest_directory_parse_error_does_not_echo_parser_library_message(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """``ingest_directory`` copies each file's ``IngestResult`` onto the wire the same way."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    document = _write_pdf(corpus)
    converter = MagicMock(side_effect=RuntimeError(_PARSER_LIBRARY_MSG))
    pipeline = mock_pipeline()
    pipeline.ingest_directory = _real_parse_pipeline().ingest_directory

    with patch.object(DocumentParser, "_parse_pdf", converter), caplog.at_level(logging.WARNING):
        result, wire = await _wire(_tools(pipeline), "ingest_directory", path=str(corpus), collection="col")

    converter.assert_called_once()
    assert isinstance(result, list) and len(result) == 1, wire
    _assert_parse_error_without_leak(result[0], wire, document)
    assert_logged_with_traceback(caplog, _PARSER_LIBRARY_MSG)


def _run_inline(fn: Callable[..., Any], *args: Any) -> Future[Any]:
    """``ProcessPoolExecutor.submit`` stand-in: runs the real worker entry point in-process."""
    future: Future[Any] = Future()
    future.set_result(fn(*args))
    return future


async def test_ingest_file_parse_error_does_not_echo_docling_worker_payload(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The real worker entry point ``_docling_to_markdown`` catches the docling failure and
    returns ``(False, "<ExceptionType>: <message>")``; the real ``_parse_with_docling`` turns
    that payload into a ParseError, which must not reach the wire."""
    pool = MagicMock()
    pool.submit.side_effect = _run_inline
    converter = MagicMock()
    converter.convert.side_effect = RuntimeError(_PARSER_LIBRARY_MSG)

    with (
        patch.object(DocumentParser, "_docling_pool", return_value=pool),
        patch.object(archon_parser, "_build_docling_converter", return_value=converter),
        caplog.at_level(logging.WARNING),
    ):
        result, wire, document = await _ingest_pdf(tmp_path)

    assert pool.submit.call_args.args[0] is archon_parser._docling_to_markdown
    converter.convert.assert_called_once()
    _assert_parse_error_without_leak(result, wire, document)
    assert_logged_with_traceback(caplog, f"RuntimeError: {_PARSER_LIBRARY_MSG}")


async def test_ingest_file_defref_parse_failure_warning_does_not_echo_parser_exception(
    tmp_path: Path, connected_store: Any, col_name: str, caplog: pytest.LogCaptureFixture
) -> None:
    """``DefRefExtractor``'s tree-sitter failure reaches ``warnings``, the ingest still succeeds."""
    source = write_defref_source(tmp_path)
    walk = MagicMock(side_effect=RuntimeError(DEFREF_PARSE_MSG))
    pipeline = defref_pipeline(connected_store)
    tools = _tools(pipeline, app_state=ingest_app_state(pipeline, search_store=connected_store))

    with patch.object(defref_extractor, "_parse_and_walk", walk), caplog.at_level(logging.WARNING):
        result, wire = await _wire(tools, "ingest_file", path=str(source), collection=col_name)

    walk.assert_called_once()
    assert isinstance(result, dict) and result.get("status") == "ok", wire
    expected = defref_extractor.DEFREF_PARSE_FAILED_WARNING.format(file_path=str(source.resolve()))
    assert expected in result.get("warnings", []), wire
    assert LEAK_NEEDLE not in wire, f"def/ref parser exception leaked onto the MCP wire: {wire!r}"
    assert_logged_with_traceback(caplog, DEFREF_PARSE_MSG)
