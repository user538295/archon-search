"""``SearchService.search_with_context`` (unit): the hits-with-neighbours outcome, the hits-only ACL gate, the filters, the error kinds and
the failure events it logs (the same ones ``search`` logs; telemetry and stage timings: ``test_search_with_context_telemetry.py``)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from archon_search._types import ChunkRecord, SearchResult
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.filters import SearchFilters
from archon_search.pipeline import (
    MetadataLookupError,
    SearchPipelineResult,
    SearchWithContextResult,
)
from archon_search.services import search_service as search_service_module
from archon_search.services.authz import AuthIdentity
from archon_search.services.request_hyde import HYDE_EXPANSION_FAILED_WARNING
from archon_search.services.search_command import (
    SearchWithContextCommand,
    build_search_filters,
)
from archon_search.services.search_service import (
    SearchService,
    SearchWithContextHit,
    SearchWithContextOutcome,
)
from archon_search.services.service_error import (
    INVALID_SEARCH_FILTERS_DETAIL,
    SEARCH_FAILED_DETAIL,
    ServiceError,
    ServiceErrorKind,
)
from archon_search.services.service_steps import AclGate
from tests._hyde_stubs import stub_hyde_generator

_NAMESPACE = "tenant"
_CALLER = AuthIdentity(namespace=_NAMESPACE, admin=False)
_COLLECTION = "docs"
_COLLECTION_MODEL = "collection-model"
_GLOBAL_MODEL = "global-model"
_SERVICE_LOGGER = "archon_search.services.search_service"
_QUERY_TEXT = "the-secret-query"
_EXCEPTION_TEXT = "lance error: vector dimension 384 != 768 at /var/data/store"
_BAD_DATE = "not-a-date"
_SHORT_BUDGET_SECONDS = 0.05
_SLOW_SEARCH_SECONDS = 10
_HYDE_VECTOR = [0.1, 0.2]
_FUSION_QUERIES_USED = 3


def _embedder(*, warm: bool = True) -> MagicMock:
    embedder = MagicMock()
    embedder.is_warm = warm
    return embedder


def _hit(**overrides: Any) -> SearchResult:
    fields: dict[str, Any] = {
        "doc_id": "d1",
        "chunk_id": "d1-000001",
        "text": "text",
        "score": 0.5,
        "source_path": "a.md",
        "metadata": {"k": "v"},
        "collection": _COLLECTION,
    }
    fields.update(overrides)
    return SearchResult(**fields)


def _neighbour(index: int, **overrides: Any) -> ChunkRecord:
    fields: dict[str, Any] = {
        "doc_id": "d1",
        "chunk_id": f"d1-{index:06d}",
        "text": f"chunk {index}",
        "vector": [0.1],
        "source_path": "a.md",
        "indexed_at": "2026-01-01T00:00:00Z",
    }
    fields.update(overrides)
    return ChunkRecord(**fields)


def _item(hit: SearchResult, before: list[ChunkRecord] | None = None, after: list[ChunkRecord] | None = None) -> dict[str, Any]:
    return {"result": hit, "context_before": before or [], "context_after": after or []}


def _result(items: list[dict[str, Any]] | None = None, **flags: Any) -> SearchWithContextResult:
    items = items if items is not None else [_item(_hit())]
    return SearchWithContextResult(
        results=items,
        pipeline_result=SearchPipelineResult(results=[item["result"] for item in items], acl_filtered=False, **flags),
    )


def _pipeline(*, result: SearchWithContextResult | None = None) -> MagicMock:
    pipeline = MagicMock()
    pipeline.global_embedder = _embedder()
    pipeline.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name=_COLLECTION, namespace=_NAMESPACE, active_embedding_model=_COLLECTION_MODEL)
    )
    pipeline.warmup_models = AsyncMock(return_value=True)
    pipeline.search_with_context = AsyncMock(return_value=result if result is not None else _result())
    return pipeline


def _cache(embedder: MagicMock | None = None) -> MagicMock:
    cache = MagicMock()
    cache.get_or_load = AsyncMock(return_value=embedder if embedder is not None else _embedder())
    return cache


def _config() -> SearchConfig:
    config = SearchConfig()
    config.embedding_model = _GLOBAL_MODEL
    return config


def _service(pipeline: MagicMock | None = None, *, cache: MagicMock | None = None) -> SearchService:
    return SearchService(pipeline if pipeline is not None else _pipeline(), _config(), embedder_cache=cache)


def _command(**overrides: Any) -> SearchWithContextCommand:
    fields: dict[str, Any] = {"query": _QUERY_TEXT, "collection": _COLLECTION}
    fields.update(overrides)
    return SearchWithContextCommand(**fields)


async def _failure(service: SearchService, command: SearchWithContextCommand) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        await service.search_with_context(command, _CALLER)
    return caught.value


def _events(caplog: pytest.LogCaptureFixture, event_type: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event_type", None) == event_type]


async def test_swc_window_zero_returns_hits_with_empty_context_lists() -> None:
    pipeline = _pipeline()
    service = _service(pipeline)

    outcome = await service.search_with_context(_command(context_window=0), _CALLER)

    assert isinstance(outcome, SearchWithContextOutcome)
    (hit,) = outcome.results
    assert isinstance(hit, SearchWithContextHit)
    assert (hit.context_before, hit.context_after) == ((), ())
    assert pipeline.search_with_context.await_args.args[2] == 0


async def test_swc_default_window_and_neighbours_reach_the_outcome_in_order() -> None:
    before, after = [_neighbour(0)], [_neighbour(2), _neighbour(3)]
    pipeline = _pipeline(result=_result([_item(_hit(), before, after)]))

    outcome = await _service(pipeline).search_with_context(_command(), _CALLER)

    (hit,) = outcome.results
    assert hit.context_before == tuple(before)
    assert hit.context_after == tuple(after)
    assert pipeline.search_with_context.await_args.args[2] == 1


async def test_swc_acl_gate_is_on_hits_only_and_null_without_acl_context() -> None:
    neighbour = _neighbour(0, acl=[_NAMESPACE], acl_source="sidecar")
    pipeline = _pipeline(result=_result([_item(_hit(acl=[_NAMESPACE], acl_source="sidecar"), [neighbour])]))

    gated = await _service(pipeline).search_with_context(_command(acl_context=True), _CALLER)
    plain = await _service(pipeline).search_with_context(_command(), _CALLER)

    assert gated.results[0].acl_gate == AclGate(
        allowed_principals=[_NAMESPACE], source="sidecar", sidecar_path=None, warnings=[]
    )
    assert gated.results[0].context_before[0].acl == [_NAMESPACE]
    assert not hasattr(gated.results[0].context_before[0], "acl_gate")
    assert plain.results[0].acl_gate is None


async def test_swc_applied_filters_is_null_without_filters_and_the_parsed_filters_otherwise() -> None:
    nested = SearchFilters(file_type="md", include_metadata=True)
    flat = build_search_filters(language="en")

    without = await _service().search_with_context(_command(), _CALLER)
    with_nested = await _service().search_with_context(_command(filters=nested), _CALLER)
    with_flat = await _service().search_with_context(_command(filters=flat), _CALLER)

    assert without.applied_filters is None
    assert with_nested.applied_filters is nested
    assert with_flat.applied_filters is flat
    assert with_nested.include_metadata is True
    assert without.include_metadata is False


async def test_swc_invalid_flat_or_nested_filter_is_the_same_validation_error_as_search() -> None:
    # The service receives parsed ``SearchFilters``: the flat form is rejected by the one shared builder (the same one
    # ``search`` uses), the nested form by the model itself, before any command exists.
    with pytest.raises(ServiceError) as flat:
        build_search_filters(indexed_after=_BAD_DATE)
    with pytest.raises(ValidationError):
        SearchFilters(indexed_after=_BAD_DATE)

    assert (flat.value.kind, flat.value.detail) == (ServiceErrorKind.VALIDATION, INVALID_SEARCH_FILTERS_DETAIL)


async def test_swc_normaliser_runs_before_any_store_call() -> None:
    pipeline = _pipeline()

    failure = await _failure(_service(pipeline), _command(collection="  "))

    assert failure.kind is ServiceErrorKind.VALIDATION
    pipeline.get_collection_meta.assert_not_called()


@pytest.mark.parametrize(
    "boom",
    [RuntimeError(_EXCEPTION_TEXT), ValueError("per-hit store failure"), TimeoutError("socket ETIMEDOUT")],
)
async def test_swc_unexpected_exception_and_a_store_value_error_are_internal_error_with_nothing_partial(
    boom: Exception,
) -> None:
    pipeline = _pipeline()
    pipeline.search_with_context = AsyncMock(side_effect=boom)

    failure = await _failure(_service(pipeline), _command())

    assert failure.kind is ServiceErrorKind.INTERNAL
    assert failure.detail == SEARCH_FAILED_DETAIL
    assert failure.__cause__ is boom


async def test_swc_failure_branches_log_the_same_events_as_search(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_service_module, "_SEARCH_TIMEOUT_SECONDS", _SHORT_BUDGET_SECONDS)
    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        pipeline = _pipeline()
        pipeline.search_with_context = AsyncMock(side_effect=RuntimeError(_EXCEPTION_TEXT))
        await _failure(_service(pipeline), _command())
        (pipeline_failure,) = _events(caplog, "search_pipeline_failure")
        assert pipeline_failure.levelno == logging.ERROR
        assert pipeline_failure.exc_info is not None

        async def slow(*_args: Any, **_kwargs: Any) -> SearchWithContextResult:
            await asyncio.sleep(_SLOW_SEARCH_SECONDS)
            return _result()

        pipeline = _pipeline()
        pipeline.search_with_context = slow
        await _failure(_service(pipeline), _command())
        (timeout,) = _events(caplog, "search_timeout")
        assert timeout.collection == _COLLECTION

        pipeline = _pipeline()
        pipeline.get_collection_meta = AsyncMock(side_effect=MetadataLookupError("down"))
        await _failure(_service(pipeline), _command())
        meta_failure = [r for r in caplog.records if "meta lookup failed" in r.getMessage()]
        assert [r.levelno for r in meta_failure] == [logging.ERROR]

        pipeline = _pipeline()
        pipeline.search_with_context = AsyncMock(side_effect=EmbedderNotReadyError("loading"))
        failure = await _failure(_service(pipeline), _command())
        assert failure.kind is ServiceErrorKind.EMBEDDER_NOT_READY
        assert any(
            r.levelno == logging.WARNING and "embedder not ready" in r.getMessage() for r in caplog.records
        )

    assert _QUERY_TEXT not in caplog.text
    assert _EXCEPTION_TEXT not in "".join(r.getMessage() for r in caplog.records)


async def test_swc_unknown_collection_logs_no_failure_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = _pipeline()
    pipeline.get_collection_meta = AsyncMock(return_value=None)
    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        not_found = await _failure(_service(pipeline), _command())

    assert not_found.kind is ServiceErrorKind.NOT_FOUND
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_swc_pipeline_receives_the_collection_embedder_and_the_degrade_flags() -> None:
    embedder = _embedder()
    pipeline = _pipeline()

    await _service(pipeline, cache=_cache(embedder)).search_with_context(_command(top_k=2), _CALLER)

    call = pipeline.search_with_context.await_args
    assert call.args[3] == _NAMESPACE
    assert call.kwargs["embedder"] is embedder
    assert (call.kwargs["rerank"], call.kwargs["fts_only"], call.kwargs["top_k"]) == (True, False, 2)


def _hyde_service(pipeline: MagicMock, generator: MagicMock | None, *, rag_fusion_generator: Any = None) -> SearchService:
    config = _config()
    config.hyde.enabled = True
    config.rag_fusion.enabled = True
    return SearchService(
        pipeline, config, embedder_cache=_cache(), hyde_generator=generator, rag_fusion_generator=rag_fusion_generator
    )


async def test_swc_hyde_failure_falls_back_with_a_warning_and_an_unexpected_failure_is_hyde_failed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S21: a generator that yields nothing degrades; an unexpected exception is ``hyde_failed``."""
    pipeline = _pipeline()
    degraded = await _hyde_service(pipeline, stub_hyde_generator(return_value=None)).search_with_context(
        _command(hyde=True), _CALLER
    )
    failed_pipeline = _pipeline()
    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        failure = await _failure(
            _hyde_service(failed_pipeline, stub_hyde_generator(side_effect=RuntimeError(_EXCEPTION_TEXT))),
            _command(hyde=True),
        )

    assert degraded.hyde_applied is False
    assert degraded.expansion_warning == HYDE_EXPANSION_FAILED_WARNING
    assert pipeline.search_with_context.await_args.kwargs["query_vector"] is None
    assert failure.kind is ServiceErrorKind.HYDE_FAILED
    assert failure.detail == SEARCH_FAILED_DETAIL
    assert isinstance(failure.__cause__, RuntimeError)
    failed_pipeline.search_with_context.assert_not_called()
    (pipeline_failure,) = _events(caplog, "search_pipeline_failure")
    assert pipeline_failure.levelno == logging.ERROR
    assert pipeline_failure.exc_info is not None
    assert _EXCEPTION_TEXT not in "".join(r.getMessage() for r in caplog.records)
    assert _QUERY_TEXT not in "".join(r.getMessage() for r in caplog.records)


async def test_swc_hyde_vector_is_resolved_before_the_pipeline_call_and_reported_applied() -> None:
    generator = stub_hyde_generator(return_value=_HYDE_VECTOR)
    pipeline = _pipeline()

    outcome = await _hyde_service(pipeline, generator).search_with_context(_command(hyde=True), _CALLER)

    assert pipeline.search_with_context.await_args.kwargs["query_vector"] == _HYDE_VECTOR
    assert (outcome.hyde_applied, outcome.expansion_used) == (True, True)


async def test_swc_rag_fusion_wins_over_hyde_and_reports_its_three_fields() -> None:
    """S22: with or without ``hyde=true``, the HyDE generator is never called."""
    generator = stub_hyde_generator(return_value=_HYDE_VECTOR)
    fusion_generator = MagicMock()
    pipeline = _pipeline(
        result=_result(rag_fusion_applied=True, rag_fusion_queries_used=_FUSION_QUERIES_USED, rag_fusion_attempted=True)
    )
    service = _hyde_service(pipeline, generator, rag_fusion_generator=fusion_generator)

    with_hyde = await service.search_with_context(_command(hyde=True, rag_fusion=True), _CALLER)
    without_hyde = await service.search_with_context(_command(rag_fusion=True), _CALLER)

    generator.generate.assert_not_called()
    for call in pipeline.search_with_context.await_args_list:
        assert call.kwargs["rag_fusion"] is True
        assert call.kwargs["rag_fusion_generator"] is fusion_generator
        assert call.kwargs["query_vector"] is None
    assert pipeline.search_with_context.await_count == 2
    for outcome in (with_hyde, without_hyde):
        assert outcome.hyde_applied is False
        assert outcome.expansion_warning is None
        assert (outcome.rag_fusion_applied, outcome.rag_fusion_queries_used, outcome.rag_fusion_attempted) == (
            True,
            _FUSION_QUERIES_USED,
            True,
        )
        assert outcome.expansion_used is True
