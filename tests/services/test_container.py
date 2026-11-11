"""The services container: one factory per service, one ``SearchService``, ``ExplainService``, ``RouteService`` and ``JobsService`` class, whichever adapter calls it."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from archon_search.config import SearchConfig
from archon_search.jobs.store import JobStore
from archon_search.services.container import (
    build_explain_service,
    build_explain_service_from_state,
    build_jobs_service,
    build_jobs_service_from_state,
    build_route_service,
    build_route_service_from_state,
    build_search_service,
    build_search_service_from_state,
)
from archon_search.services.explain_service import ExplainService
from archon_search.services.jobs_service import JobsService
from archon_search.services.route_service import RouteService
from archon_search.services.search_service import SearchService


def _collaborators() -> dict[str, MagicMock]:
    return {
        "embedder_cache": MagicMock(name="embedder_cache"),
        "hyde_generator": MagicMock(name="hyde_generator"),
        "rag_fusion_generator": MagicMock(name="rag_fusion_generator"),
        "telemetry_writer": MagicMock(name="telemetry_writer"),
        "doc_id_hasher": MagicMock(name="doc_id_hasher"),
    }


def test_container_builds_the_same_service_class_whatever_the_callers_arguments() -> None:
    """Minimal (MCP/shim-style), full and state-based wiring all construct ``SearchService`` with the same arguments."""
    pipeline, config = MagicMock(), SearchConfig()
    collaborators = _collaborators()
    state = SimpleNamespace(pipeline=pipeline, config=config, **collaborators)
    with patch("archon_search.services.container.SearchService") as service_class:
        build_search_service(pipeline, config)
        build_search_service(pipeline, config, **collaborators)
        build_search_service_from_state(state)
    minimal_call, full_call, state_call = service_class.call_args_list
    assert minimal_call.args == (pipeline, config)
    assert minimal_call.kwargs == dict.fromkeys(collaborators)
    assert full_call.args == (pipeline, config)
    assert full_call.kwargs == collaborators
    assert state_call == full_call


def test_container_returns_a_real_search_service_carrying_the_collaborators() -> None:
    """Unpatched, the factory returns the class itself, not a subclass or wrapper."""
    collaborators = _collaborators()
    service = build_search_service(MagicMock(), SearchConfig(), **collaborators)
    assert type(service) is SearchService
    assert service._embedder_cache is collaborators["embedder_cache"]
    assert service._doc_id_hasher is collaborators["doc_id_hasher"]


def test_container_reads_app_state_per_call_so_swapped_objects_are_seen() -> None:
    """A pipeline, config or writer swapped on the state after the first build is used by the next build."""
    state = SimpleNamespace(pipeline=MagicMock(name="first"), config=SearchConfig())
    first = build_search_service_from_state(state)
    swapped_pipeline, swapped_config, writer = MagicMock(name="second"), SearchConfig(), MagicMock()
    state.pipeline = swapped_pipeline
    state.config = swapped_config
    state.telemetry_writer = writer
    second = build_search_service_from_state(state)
    assert first._pipeline is not swapped_pipeline
    assert first._telemetry_writer is None
    assert second._pipeline is swapped_pipeline
    assert second._config is swapped_config
    assert second._telemetry_writer is writer


def test_state_without_optional_collaborators_builds_with_none() -> None:
    """Absent optional attributes (cache, generators, writer, hasher) are ``None``, not an error."""
    service = build_search_service_from_state(SimpleNamespace(pipeline=MagicMock(), config=SearchConfig()))
    assert service._embedder_cache is None
    assert service._hyde_generator is None
    assert service._rag_fusion_generator is None
    assert service._telemetry_writer is None
    assert service._doc_id_hasher is None


@pytest.mark.parametrize("missing", ["pipeline", "config"])
def test_state_without_pipeline_or_config_fails_loudly(missing: str) -> None:
    """The two required collaborators are never defaulted."""
    attributes = {"pipeline": MagicMock(), "config": SearchConfig()}
    del attributes[missing]
    with pytest.raises(AttributeError):
        build_search_service_from_state(SimpleNamespace(**attributes))


def _explain_collaborators() -> dict[str, MagicMock]:
    return {
        "embedder_cache": MagicMock(name="embedder_cache"),
        "hyde_generator": MagicMock(name="hyde_generator"),
        "rag_fusion_generator": MagicMock(name="rag_fusion_generator"),
        "telemetry_writer": MagicMock(name="telemetry_writer"),
    }


def test_container_builds_the_explain_service_per_call_from_state() -> None:
    """Minimal, full and state-based wiring construct ``ExplainService`` with the same arguments; the state is read afresh."""
    pipeline, config = MagicMock(), SearchConfig()
    collaborators = _explain_collaborators()
    state = SimpleNamespace(pipeline=pipeline, config=config, **collaborators)
    with patch("archon_search.services.container.ExplainService") as service_class:
        build_explain_service(pipeline, config)
        build_explain_service(pipeline, config, **collaborators)
        build_explain_service_from_state(state)
    minimal_call, full_call, state_call = service_class.call_args_list
    assert minimal_call.args == (pipeline, config)
    assert minimal_call.kwargs == dict.fromkeys(collaborators)
    assert full_call.args == (pipeline, config)
    assert full_call.kwargs == collaborators
    assert state_call == full_call

    swapped_state = SimpleNamespace(pipeline=MagicMock(name="first"), config=SearchConfig())
    first = build_explain_service_from_state(swapped_state)
    swapped_pipeline, swapped_cache = MagicMock(name="second"), MagicMock()
    swapped_state.pipeline = swapped_pipeline
    swapped_state.embedder_cache = swapped_cache
    second = build_explain_service_from_state(swapped_state)
    assert type(first) is ExplainService
    assert first._pipeline is not swapped_pipeline
    assert first._embedder_cache is None
    assert second._pipeline is swapped_pipeline
    assert second._embedder_cache is swapped_cache


def test_explain_state_without_optional_collaborators_builds_with_none() -> None:
    service = build_explain_service_from_state(SimpleNamespace(pipeline=MagicMock(), config=SearchConfig()))
    assert service._embedder_cache is None
    assert service._hyde_generator is None
    assert service._rag_fusion_generator is None
    assert service._telemetry_writer is None


@pytest.mark.parametrize("missing", ["pipeline", "config"])
def test_explain_state_without_pipeline_or_config_fails_loudly(missing: str) -> None:
    attributes = {"pipeline": MagicMock(), "config": SearchConfig()}
    del attributes[missing]
    with pytest.raises(AttributeError):
        build_explain_service_from_state(SimpleNamespace(**attributes))


def test_container_builds_the_route_service_per_call_from_state() -> None:
    """State-based wiring constructs ``RouteService`` with the same arguments as the direct builder; the state is read afresh."""
    pipeline, config = MagicMock(), SearchConfig()
    with patch("archon_search.services.container.RouteService") as service_class:
        build_route_service(pipeline, config)
        build_route_service_from_state(SimpleNamespace(pipeline=pipeline, config=config))
    direct_call, state_call = service_class.call_args_list
    assert direct_call.args == (pipeline, config)
    assert state_call == direct_call

    swapped_state = SimpleNamespace(pipeline=MagicMock(name="first"), config=SearchConfig())
    first = build_route_service_from_state(swapped_state)
    swapped_pipeline = MagicMock(name="second")
    swapped_state.pipeline = swapped_pipeline
    second = build_route_service_from_state(swapped_state)
    assert type(first) is RouteService
    assert first is not second
    assert first._pipeline is not swapped_pipeline
    assert second._pipeline is swapped_pipeline


@pytest.mark.parametrize("missing", ["pipeline", "config"])
def test_route_state_without_pipeline_or_config_fails_loudly(missing: str) -> None:
    attributes = {"pipeline": MagicMock(), "config": SearchConfig()}
    del attributes[missing]
    with pytest.raises(AttributeError):
        build_route_service_from_state(SimpleNamespace(**attributes))


def test_route_service_from_state_carries_the_telemetry_writer_and_none_when_absent() -> None:
    writer = MagicMock()
    pipeline, config = MagicMock(), SearchConfig()
    with_writer = build_route_service_from_state(SimpleNamespace(pipeline=pipeline, config=config, telemetry_writer=writer))
    without = build_route_service_from_state(SimpleNamespace(pipeline=pipeline, config=config))
    assert with_writer._telemetry_writer is writer
    assert without._telemetry_writer is None


def test_container_builds_the_jobs_service_per_call_from_state() -> None:
    """State-based wiring builds a fresh ``JobsService`` per call over ``state.job_store``; the direct builder holds the same store."""
    store = MagicMock(spec=JobStore, name="job_store")
    direct = build_jobs_service(store)
    state = SimpleNamespace(job_store=store)
    first = build_jobs_service_from_state(state)
    second = build_jobs_service_from_state(state)
    assert type(direct) is JobsService
    assert type(first) is JobsService
    assert first is not second
    assert direct._store is first._store is second._store is store

    swapped = MagicMock(name="swapped")
    state.job_store = swapped
    assert build_jobs_service_from_state(state)._store is swapped


def test_container_jobs_state_without_a_job_store_fails_loudly() -> None:
    with pytest.raises(AttributeError, match="job_store"):
        build_jobs_service_from_state(SimpleNamespace())
