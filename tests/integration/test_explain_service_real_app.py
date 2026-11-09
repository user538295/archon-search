"""``ExplainService.explain`` (pinned collection and fan-out) on the real app: real store, real pipeline, real embedder stubs.

Run with:
    uv run pytest tests/integration/test_explain_service_real_app.py --no-cov
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search.constants import DEFAULT_NAMESPACE, VALID_ACL_SOURCES
from archon_search.embedder import make_embedder
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.services.authz import AuthIdentity
from archon_search.services.container import build_explain_service_from_state
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import ExplainOutcome, ExplainService
from archon_search.services.search_budget import EMBEDDER_WARMUP_WAIT_SECONDS
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests._cold_model_builds import install_cold_embedder_build
from tests._graph_engine_stub import install_graph_engine_stub
from tests._hyde_stubs import stub_hyde_generator
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_COLLECTION = "explain-docs"
_CALLER = AuthIdentity(namespace=DEFAULT_NAMESPACE, admin=True)
_QUERY = "PaymentService handles payments"
_HYDE_VECTOR_COMPONENT = 0.1
_COLD_BUILD_SECONDS = EMBEDDER_WARMUP_WAIT_SECONDS + 0.2
_LOOKUP_DELAY_SECONDS = 0.05
_MILLISECONDS_PER_SECOND = 1000.0
_TOP_K = 3
_TIMER_TOLERANCE = 0.8
_DOCUMENT_TEXT = "PaymentService handles all payment transactions securely.\n\nOrders are shipped nightly.\n"
_OTHER_DOCUMENT_TEXT = "Shipping labels are printed at the warehouse every morning.\n"


def _ingest(
    client: Any, api_key: str, tmp_path: Path, *, name: str = "doc.txt", text: str = _DOCUMENT_TEXT
) -> None:
    path = tmp_path / name
    path.write_text(text)
    ingest_file_via_path(client, _COLLECTION, str(path), api_key=api_key)


def _command(**overrides: Any) -> ExplainCommand:
    fields: dict[str, Any] = {"query": _QUERY, "collection": _COLLECTION, "top_k": _TOP_K}
    fields.update(overrides)
    return ExplainCommand(**fields)


def _run(client: Any, command: ExplainCommand, service: ExplainService | None = None) -> ExplainOutcome:
    service = service if service is not None else build_explain_service_from_state(client.app.state)
    return client.portal.call(service.explain, command, _CALLER)


def _failure(client: Any, command: ExplainCommand, service: ExplainService | None = None) -> ServiceError:
    service = service if service is not None else build_explain_service_from_state(client.app.state)
    with pytest.raises(ServiceError) as caught:
        client.portal.call(service.explain, command, _CALLER)
    return caught.value


def _service(client: Any, **collaborators: Any) -> ExplainService:
    state = client.app.state
    return ExplainService(state.pipeline, state.config, **collaborators)


def _community_graph_store(chunk_id: str) -> MagicMock:
    from archon_search.graph_types import Community, EntityType, GraphNode

    node = GraphNode(
        id="entity-pay",
        entity_name="PaymentService",
        entity_type=EntityType.system,
        source_doc_id="stub-doc",
        collection_name=_COLLECTION,
    )
    community = Community(
        community_id="comm-payment",
        entity_ids=["entity-pay"],
        representative_chunk_ids=[chunk_id],
        built_at=datetime.now(UTC),
    )
    store = MagicMock()
    store.find_nodes_by_name = AsyncMock(return_value=[node])
    store.communities_table_exists = AsyncMock(return_value=True)
    store.get_communities_for_entities = AsyncMock(return_value=[community])
    return store


def test_explain_service_real_app_pinned_graph_hyde_and_stage_timings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S20, S30: a pinned call returns the trace with its derived fields; the timings span the lookup and are omitted when off."""
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        _ingest(client, api_key, tmp_path)
        pipeline = client.app.state.pipeline
        real_lookup = pipeline.get_collection_meta

        async def slow_lookup(*args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(_LOOKUP_DELAY_SECONDS)
            return await real_lookup(*args, **kwargs)

        monkeypatch.setattr(pipeline, "get_collection_meta", slow_lookup)

        client.app.state.config.observability.stage_timings_enabled = False
        off = _run(client, _command())
        assert off.stage_timings_ms is None
        assert off.collection == _COLLECTION
        assert off.routing is None
        assert off.embedding_model == cfg.embedding_model
        assert off.results
        assert all(hit.acl_gate.warnings == [] for hit in off.results)

        client.app.state.config.observability.stage_timings_enabled = True
        on = _run(client, _command())

        assert on.stage_timings_ms is not None
        assert on.stage_timings_ms["total"] >= _LOOKUP_DELAY_SECONDS * _MILLISECONDS_PER_SECOND * _TIMER_TOLERANCE


def test_explain_service_real_app_graph_mode_suppresses_hyde_and_bypasses_rag_fusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S20."""
    install_graph_engine_stub(monkeypatch, empty=True)
    with make_real_app(
        tmp_path, monkeypatch, graph_enabled=True, hyde_enabled=True, rag_fusion_enabled=True
    ) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        plain = _run(client, _command(top_k=1))
        chunk_id = plain.results[0].candidate.chunk_id
        client.app.state.pipeline._graph_store = _community_graph_store(chunk_id)
        hyde_generator = stub_hyde_generator(return_value=[_HYDE_VECTOR_COMPONENT])
        rag_fusion_generator = MagicMock()
        rag_fusion_generator.generate_variants = AsyncMock()
        service = _service(
            client,
            embedder_cache=client.app.state.embedder_cache,
            hyde_generator=hyde_generator,
            rag_fusion_generator=rag_fusion_generator,
        )

        outcome = _run(client, _command(graph_mode="local", hyde=True, rag_fusion=True), service)

        assert outcome.graph_mode_applied == "local"
        assert outcome.hyde_applied is False
        assert outcome.rag_fusion_applied is False
        hyde_generator.generate.assert_not_called()
        rag_fusion_generator.generate_variants.assert_not_called()
        provenanced = [hit for hit in outcome.results if hit.candidate.graph_provenance is not None]
        assert provenanced
        assert provenanced[0].candidate.graph_provenance.steps[0].community_id == "comm-payment"


def test_explain_service_real_app_graph_mode_without_built_communities_is_that_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S19: the text is rendered from the typed collection."""
    install_graph_engine_stub(monkeypatch, empty=True)
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        store = _community_graph_store("unused")
        store.communities_table_exists = AsyncMock(return_value=False)
        client.app.state.pipeline._graph_store = store

        failure = _failure(client, _command(graph_mode="local"))

        assert failure.kind is ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT
        assert failure.detail == (
            f"No community representatives found for collection {_COLLECTION!r}. Run community detection first."
        )


def test_explain_service_real_app_failing_hyde_generator_is_explain_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S21: not ``search failed``."""
    with make_real_app(tmp_path, monkeypatch, hyde_enabled=True) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        generator = stub_hyde_generator(side_effect=RuntimeError("provider down"))
        service = _service(client, embedder_cache=client.app.state.embedder_cache, hyde_generator=generator)

        failure = _failure(client, _command(hyde=True), service)

        assert failure.kind is ServiceErrorKind.EXPLAIN_FAILED
        assert failure.detail == "explain failed"


def test_explain_service_real_app_cold_embedder_is_waited_for_not_degraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S22: a fresh embedder whose first embed takes longer than search's 0.5 s bound still answers with the full trace."""
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        _ingest(client, api_key, tmp_path)
        install_cold_embedder_build(monkeypatch, _COLD_BUILD_SECONDS)
        cold = make_embedder(cfg.embedding_model)
        assert not cold.is_warm
        cache = MagicMock()
        cache.get_or_load = AsyncMock(return_value=cold)
        service = _service(client, embedder_cache=cache)

        started = time.monotonic()
        outcome = _run(client, _command(), service)
        elapsed = time.monotonic() - started

        assert elapsed >= _COLD_BUILD_SECONDS
        assert outcome.results
        assert cold.is_warm


def test_explain_service_real_app_cache_raising_embedder_not_ready_answers_that_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S23."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        cache = MagicMock()
        cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))

        failure = _failure(client, _command(), _service(client, embedder_cache=cache))

        assert failure.kind is ServiceErrorKind.EMBEDDER_NOT_READY
        assert failure.retry_after_seconds is not None


def test_explain_service_real_app_acl_gate_covers_every_result_including_an_unrecognised_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S31: a recognised source reaches the gate, an unrecognised one is null; near-misses carry no gate."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        _ingest(client, api_key, tmp_path, name="other.txt", text=_OTHER_DOCUMENT_TEXT)
        pipeline = client.app.state.pipeline
        real_explain = pipeline.explain
        baseline = _run(client, _command(top_k=1))

        async def explain_with_legacy_source(*args: Any, **kwargs: Any) -> Any:
            result = await real_explain(*args, **kwargs)
            result.top_results[0].acl_source = "legacy-provenance"
            return result

        monkeypatch.setattr(pipeline, "explain", explain_with_legacy_source)
        mutated = _run(client, _command(top_k=1))

        assert baseline.results[0].acl_gate.source in VALID_ACL_SOURCES
        assert mutated.results[0].acl_gate.source is None
        assert mutated.near_misses
        assert not any(hasattr(near, "acl_gate") for near in mutated.near_misses)


def test_explain_service_real_app_collection_of_another_namespace_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S7, S31: lookups see only the caller's namespace."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        foreign = AuthIdentity(namespace="another-tenant", admin=False)
        service = build_explain_service_from_state(client.app.state)

        with pytest.raises(ServiceError) as caught:
            client.portal.call(service.explain, _command(), foreign)

        assert caught.value.kind is ServiceErrorKind.NOT_FOUND


def test_explain_service_real_app_rerank_false_echoes_false_with_null_reranker_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S35."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)

        outcome = _run(client, _command(rerank=False))

        assert outcome.rerank is False
        assert outcome.results
        assert all(hit.candidate.score_breakdown.reranker_score is None for hit in outcome.results)


_SECOND_COLLECTION = "explain-wiki"
_OTHER_MODEL = "some/other-model"
_UNKNOWN_COLLECTION = "explain-unknown"
_TINY_FANOUT_TIMEOUT_SECONDS = 1e-9


def _ingest_second(client: Any, api_key: str, tmp_path: Path) -> None:
    path = tmp_path / "wiki.txt"
    path.write_text(_OTHER_DOCUMENT_TEXT)
    ingest_file_via_path(client, _SECOND_COLLECTION, str(path), api_key=api_key)


def _fanout_command(*names: str, **overrides: Any) -> ExplainCommand:
    fields: dict[str, Any] = {"query": _QUERY, "collection": None, "collections": names, "top_k": _TOP_K}
    fields.update(overrides)
    return ExplainCommand(**fields)


def test_explain_service_real_app_fanout_two_collections_one_on_another_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3, S5: the matching collection serves, the one on another model and the unknown one are excluded."""
    from dataclasses import replace

    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        _ingest(client, api_key, tmp_path)
        _ingest_second(client, api_key, tmp_path)
        pipeline = client.app.state.pipeline
        meta = client.portal.call(pipeline.get_collection_meta, _SECOND_COLLECTION)
        client.portal.call(
            client.app.state.search_store.update_collection_meta, replace(meta, active_embedding_model=_OTHER_MODEL)
        )

        outcome = _run(client, _fanout_command(_COLLECTION, _SECOND_COLLECTION, _UNKNOWN_COLLECTION))

        assert outcome.collection == ""
        assert outcome.routing is None
        assert outcome.embedding_model == cfg.embedding_model
        assert outcome.results
        assert {hit.candidate.collection for hit in outcome.results} == {_COLLECTION}
        assert {(e.name, e.reason) for e in outcome.excluded_collections} == {
            (_SECOND_COLLECTION, "embedding_model_mismatch"),
            (_UNKNOWN_COLLECTION, "not_found"),
        }


def test_explain_service_real_app_fanout_all_unknown_names_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S5."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)

        failure = _failure(client, _fanout_command(_UNKNOWN_COLLECTION, "another-unknown"))

        assert failure.kind is ServiceErrorKind.NOT_FOUND
        assert _UNKNOWN_COLLECTION not in failure.detail


def test_explain_service_real_app_fanout_of_another_namespace_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S5, S7: a collection of another namespace is unknown to the caller, so nothing leaks."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        foreign = AuthIdentity(namespace="another-tenant", admin=False)
        service = build_explain_service_from_state(client.app.state)

        with pytest.raises(ServiceError) as caught:
            client.portal.call(service.explain, _fanout_command(_COLLECTION), foreign)

        assert caught.value.kind is ServiceErrorKind.NOT_FOUND


def test_explain_service_real_app_fanout_timings_are_present_only_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)

        client.app.state.config.observability.stage_timings_enabled = False
        assert _run(client, _fanout_command(_COLLECTION)).stage_timings_ms is None

        client.app.state.config.observability.stage_timings_enabled = True
        assert _run(client, _fanout_command(_COLLECTION)).stage_timings_ms is not None


def test_explain_service_real_app_fanout_timeout_is_the_timeout_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S25: a fan-out budget no leg can meet."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        _ingest_second(client, api_key, tmp_path)
        monkeypatch.setattr(client.app.state.pipeline, "_fanout_timeout_seconds", _TINY_FANOUT_TIMEOUT_SECONDS)

        failure = _failure(client, _fanout_command(_COLLECTION, _SECOND_COLLECTION))

        assert failure.kind is ServiceErrorKind.TIMEOUT


def test_explain_service_real_app_routed_results_equal_the_embed_twice_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2, S52: a routed call explains the chosen collection and, reusing the routing vector, ranks as the pinned call does."""
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        _ingest(client, api_key, tmp_path)

        routed = _run(client, _command(collection=None))
        pinned = _run(client, _command())

        assert routed.collection == _COLLECTION
        assert routed.embedding_model == cfg.embedding_model
        assert routed.routing is not None
        assert routed.routing.chosen_collection == _COLLECTION
        assert [c.collection for c in routed.routing.candidates] == [_COLLECTION]
        assert pinned.routing is None
        assert routed.results
        assert [h.candidate for h in routed.results] == [h.candidate for h in pinned.results]
        assert routed.near_misses == pinned.near_misses


def test_explain_service_real_app_routed_in_an_empty_namespace_is_no_collections_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S8: nothing to route to."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, _api_key):
        failure = _failure(client, _command(collection=None))

        assert failure.kind is ServiceErrorKind.NO_COLLECTIONS_AVAILABLE


def test_explain_service_real_app_writes_one_jsonl_entry_without_the_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S28, S29: one entry per call under the label ``explain``; the entry holds no query text."""
    with make_real_app(tmp_path, monkeypatch, telemetry_enabled=True) as (client, cfg, api_key):
        _ingest(client, api_key, tmp_path)
        _run(client, _command())
        assert _failure(client, _command(collection="missing-docs")).kind is ServiceErrorKind.NOT_FOUND
        client.app.state.pipeline.explain = AsyncMock(side_effect=RuntimeError(_QUERY))
        assert _failure(client, _command()).kind is ServiceErrorKind.EXPLAIN_FAILED

    lines = [
        line for path in Path(cfg.telemetry.log_dir).glob("*.jsonl") for line in path.read_text().splitlines() if line.strip()
    ]
    entries = [json.loads(line) for line in lines if json.loads(line)["endpoint"] == "explain"]
    assert [(e["status"], e["collection"] if e["status"] == "ok" else None) for e in entries] == [
        ("ok", _COLLECTION),
        ("internal_error", None),
    ]
    assert all(_QUERY not in line for line in lines)
