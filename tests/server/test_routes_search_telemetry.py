"""Tests for telemetry emission in POST /search handler."""
from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from archon_search.collection_meta import CollectionMeta
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.pipeline import SearchPipelineResult
from archon_search.telemetry.entry import TelemetryEntry
from archon_search.telemetry.writer import TelemetryWriter

# ---------------------------------------------------------------------------
# Minimal test app helper
# ---------------------------------------------------------------------------


def _make_test_app(
    writer: TelemetryWriter | None = None,
    pipeline_mock: MagicMock | None = None,
) -> FastAPI:
    """Create a minimal FastAPI app with only the search router and mocked state."""
    from archon_search.config import SearchConfig
    from archon_search.server import routes_search

    app = FastAPI()
    app.state.telemetry_writer = writer
    app.state.config = SearchConfig()

    # Build a default pipeline mock if none supplied.
    if pipeline_mock is None:
        pipeline_mock = MagicMock()
        pipeline_mock.warmup_models = AsyncMock(return_value=True)
        pipeline_mock.get_collection_meta = AsyncMock(
            return_value=CollectionMeta(name="col", namespace="default")
        )
        pipeline_mock.search = AsyncMock(
            return_value=SearchPipelineResult(results=[], acl_filtered=False)
        )

    app.state.pipeline = pipeline_mock

    # Inject namespace into request.state so the handler can read it without real middleware.
    @app.middleware("http")
    async def _inject_namespace(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.namespace = DEFAULT_NAMESPACE
        return await call_next(request)

    app.include_router(routes_search.router)
    return app


def _make_mock_writer() -> MagicMock:
    return MagicMock(spec=TelemetryWriter)


# ---------------------------------------------------------------------------
# Test 1: store exception enqueues a telemetry entry
# ---------------------------------------------------------------------------


def test_store_exception_enqueues_telemetry_entry() -> None:
    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(side_effect=RuntimeError("store boom"))

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "test query"})

    assert response.status_code == 500
    assert writer_mock.enqueue.call_count == 1
    entry = writer_mock.enqueue.call_args.args[0]
    assert entry.endpoint == "search"
    assert entry.status == "internal_error"
    assert entry.error_kind == "other"
    assert entry.latency_ms > 0


# ---------------------------------------------------------------------------
# Test 2: embedder exception enqueues a telemetry entry
# ---------------------------------------------------------------------------


def test_embedder_exception_enqueues_telemetry_entry() -> None:
    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(side_effect=RuntimeError("model crashed"))

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "test query"})

    assert response.status_code == 500
    assert writer_mock.enqueue.call_count == 1
    entry = writer_mock.enqueue.call_args.args[0]
    assert entry.endpoint == "search"
    assert entry.status == "internal_error"
    assert entry.error_kind == "other"
    assert entry.latency_ms > 0


# ---------------------------------------------------------------------------
# Test 3: reranker exception enqueues a telemetry entry
# ---------------------------------------------------------------------------


def test_reranker_exception_enqueues_telemetry_entry() -> None:
    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(side_effect=ValueError("score count mismatch"))

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "test query"})

    assert response.status_code == 500
    assert writer_mock.enqueue.call_count == 1
    entry = writer_mock.enqueue.call_args.args[0]
    assert entry.endpoint == "search"
    assert entry.status == "internal_error"
    assert entry.error_kind == "other"
    assert entry.latency_ms > 0


# ---------------------------------------------------------------------------
# Test 4: pipeline failure logs structured event_type and never leaks query text
# ---------------------------------------------------------------------------


def test_pipeline_failure_logs_structured_event_type(caplog: pytest.LogCaptureFixture) -> None:
    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(side_effect=RuntimeError("pipeline crash"))

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with caplog.at_level(logging.ERROR, logger="archon_search"), TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/search",
            json={"collection": "col", "query": "SENTINEL_QUERY_PRIVACY_CHECK_XYZ"},
        )

    assert response.status_code == 500

    error_records = [
        r
        for r in caplog.records
        if r.name.startswith("archon_search")
        and r.levelno == logging.ERROR
        and hasattr(r, "event_type")
    ]
    assert len(error_records) == 1
    assert error_records[0].event_type == "search_pipeline_failure"
    assert error_records[0].exc_info is not None

    # Privacy check: sentinel must not appear in any log message under the archon_search logger tree
    sentinel = "SENTINEL_QUERY_PRIVACY_CHECK_XYZ"
    app_records = [r for r in caplog.records if r.name.startswith("archon_search")]
    assert app_records, "no archon_search records captured; the privacy check would be vacuous"
    for record in app_records:
        assert sentinel not in record.message
        assert sentinel not in record.getMessage()
    assert sentinel not in caplog.text


# ---------------------------------------------------------------------------
# Test 5: telemetry enqueue failure does not break the route
# ---------------------------------------------------------------------------


def test_telemetry_enqueue_failure_does_not_break_route(
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer_mock = _make_mock_writer()
    writer_mock.enqueue.side_effect = RuntimeError("telemetry down")

    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(side_effect=RuntimeError("pipeline crash"))

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with caplog.at_level(logging.WARNING, logger="archon_search"), TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "test"})

    assert response.status_code == 500
    assert any(
        "telemetry enqueue failed" in r.message
        and r.levelno == logging.WARNING
        and r.name.startswith("archon_search")
        for r in caplog.records
    )


# ---------------------------------------------------------------------------
# Test 6: sequential failure then success on the same app
# ---------------------------------------------------------------------------


def test_sequential_failure_then_success_on_same_app() -> None:
    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(
        side_effect=[
            RuntimeError("boom"),
            SearchPipelineResult(results=[], acl_filtered=False),
        ]
    )

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    # Use a persistent TestClient across both requests
    with TestClient(app, raise_server_exceptions=False) as client:
        first_response = client.post("/search", json={"collection": "col", "query": "first"})
        second_response = client.post("/search", json={"collection": "col", "query": "second"})

    assert first_response.status_code == 500
    assert second_response.status_code == 200
    # Failure path + success path both enqueue telemetry
    assert writer_mock.enqueue.call_count == 2
    error_entry = writer_mock.enqueue.call_args_list[0].args[0]
    assert error_entry.latency_ms > 0


# ---------------------------------------------------------------------------
# Test 7: a response-rendering failure after the service answered
# ---------------------------------------------------------------------------


def test_response_rendering_failure_is_a_plain_500_after_the_service_recorded_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The service records the search it ran (success) before the adapter renders; a rendering failure is a plain 500.

    Rendering is the adapter's job and the adapter holds no telemetry (S77), so such a failure adds no error entry:
    exactly one entry exists, the success the service recorded.
    """
    from archon_search._types import SearchResult
    from archon_search.server.schemas import SearchResultSchema

    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    # Return a non-empty result so from_result is actually called
    fake_result = SearchResult(
        doc_id="a" * 64,
        chunk_id="a" * 64 + "-000000",
        text="some text",
        score=0.9,
        source_path="/path/to/doc.md",
    )
    pipeline_mock.search = AsyncMock(
        return_value=SearchPipelineResult(results=[fake_result], acl_filtered=False)
    )

    monkeypatch.setattr(SearchResultSchema, "from_result", staticmethod(lambda r, **_kw: (_ for _ in ()).throw(ValueError("bad row"))))

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "test"})

    assert response.status_code == 500
    assert "bad row" not in response.text
    assert writer_mock.enqueue.call_count == 1
    entry = writer_mock.enqueue.call_args.args[0]
    assert entry.endpoint == "search"
    assert entry.status == "ok"
    assert entry.latency_ms > 0


# ---------------------------------------------------------------------------
# Test 8: healthy search enqueues one success telemetry entry
# ---------------------------------------------------------------------------


def test_healthy_search_enqueues_success_telemetry() -> None:
    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(
        return_value=SearchPipelineResult(results=[], acl_filtered=False)
    )

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "a healthy query"})

    assert response.status_code == 200
    assert writer_mock.enqueue.call_count == 1
    entry = writer_mock.enqueue.call_args.args[0]
    assert entry.endpoint == "search"
    assert entry.status == "ok"
    assert entry.latency_ms > 0


# ---------------------------------------------------------------------------
# Test 9: query text never in error enqueue args
# ---------------------------------------------------------------------------


def test_query_text_never_in_error_enqueue_args() -> None:
    sentinel = "PRIVACY-LEAK-SENTINEL-SEARCH-ERROR-ABC"
    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(side_effect=RuntimeError("boom"))

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": sentinel})

    assert response.status_code == 500
    entry = writer_mock.enqueue.call_args.args[0]
    assert sentinel not in str(entry.model_dump())


# ---------------------------------------------------------------------------
# Test 10: writer=None + pipeline failure does not crash
# ---------------------------------------------------------------------------


def test_writer_none_pipeline_failure_does_not_crash() -> None:
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )
    pipeline_mock.search = AsyncMock(side_effect=RuntimeError("crash"))

    app = _make_test_app(writer=None, pipeline_mock=pipeline_mock)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "test"})

    assert response.status_code == 500


# ---------------------------------------------------------------------------
# Test 11: pipeline timeout returns 504 and enqueues telemetry
# ---------------------------------------------------------------------------


def test_search_pipeline_timeout_returns_504_and_enqueues_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import asyncio

    import archon_search.services.search_service as search_service_module

    monkeypatch.setattr(search_service_module, "_SEARCH_TIMEOUT_SECONDS", 0.05)

    writer_mock = _make_mock_writer()
    pipeline_mock = MagicMock()
    pipeline_mock.warmup_models = AsyncMock(return_value=True)
    pipeline_mock.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="col", namespace="default")
    )

    async def _slow_search(*args, **kwargs):
        await asyncio.sleep(60)

    pipeline_mock.search = _slow_search

    app = _make_test_app(writer=writer_mock, pipeline_mock=pipeline_mock)

    with caplog.at_level(logging.ERROR, logger="archon_search"), TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/search", json={"collection": "col", "query": "test"})

    assert response.status_code == 504
    assert writer_mock.enqueue.call_count == 1
    entry = writer_mock.enqueue.call_args.args[0]
    assert entry.endpoint == "search"
    assert entry.status == "timeout"
    assert entry.error_kind == "timeout"
    assert entry.latency_ms > 0

    error_records = [
        r
        for r in caplog.records
        if r.name.startswith("archon_search")
        and r.levelno == logging.ERROR
        and hasattr(r, "event_type")
    ]
    assert len(error_records) == 1
    assert error_records[0].event_type == "search_timeout"


# ---------------------------------------------------------------------------
# Test 12: correlation_id is threaded into the search telemetry entry
# ---------------------------------------------------------------------------


def _make_test_app_with_correlation(
    writer: MagicMock | None = None,
    pipeline_mock: MagicMock | None = None,
    request_id: str = "search-req-id-abc",
) -> FastAPI:
    """Like _make_test_app but also sets the correlation_id ContextVar."""
    from archon_search.config import SearchConfig
    from archon_search.observability import correlation_id as _correlation_id
    from archon_search.server import routes_search

    app = FastAPI()
    app.state.telemetry_writer = writer
    app.state.config = SearchConfig()

    if pipeline_mock is None:
        pipeline_mock = MagicMock()
        pipeline_mock.warmup_models = AsyncMock(return_value=True)
        pipeline_mock.get_collection_meta = AsyncMock(
            return_value=CollectionMeta(name="col", namespace="default")
        )
        pipeline_mock.search = AsyncMock(
            return_value=SearchPipelineResult(results=[], acl_filtered=False)
        )

    app.state.pipeline = pipeline_mock

    @app.middleware("http")
    async def _inject_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.namespace = DEFAULT_NAMESPACE
        token = _correlation_id.set(request_id)
        try:
            return await call_next(request)
        finally:
            _correlation_id.reset(token)

    app.include_router(routes_search.router)
    return app


def test_search_telemetry_has_correlation_id() -> None:
    """POST /search telemetry entry carries the correlation_id set by middleware."""
    request_id = "search-corr-id-99999"
    writer_mock = _make_mock_writer()
    app = _make_test_app_with_correlation(writer=writer_mock, request_id=request_id)

    with TestClient(app) as client:
        response = client.post("/search", json={"collection": "col", "query": "test"})

    assert response.status_code == 200
    writer_mock.enqueue.assert_called_once()
    entry: TelemetryEntry = writer_mock.enqueue.call_args.args[0]
    assert entry.correlation_id == request_id


def test_search_telemetry_correlation_id_not_query() -> None:
    """JSONL telemetry entry has correlation_id field but NOT a query field."""
    request_id = "no-query-check-search"
    writer_mock = _make_mock_writer()
    app = _make_test_app_with_correlation(writer=writer_mock, request_id=request_id)

    with TestClient(app) as client:
        response = client.post("/search", json={"collection": "col", "query": "secret search"})

    assert response.status_code == 200
    writer_mock.enqueue.assert_called_once()
    entry: TelemetryEntry = writer_mock.enqueue.call_args.args[0]
    dumped = entry.model_dump()
    assert "correlation_id" in dumped
    assert "query" not in dumped
