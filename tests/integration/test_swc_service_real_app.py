"""``SearchService.search_with_context`` on the real app: real store, real pipeline, a multi-chunk document.

Run with:
    uv run pytest tests/integration/test_swc_service_real_app.py --no-cov
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._types import ChunkRecord
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.services import search_service as search_service_module
from archon_search.services.authz import AuthIdentity
from archon_search.services.container import build_search_service_from_state
from archon_search.services.request_hyde import HYDE_EXPANSION_FAILED_WARNING
from archon_search.services.search_command import SearchWithContextCommand
from archon_search.services.search_service import (
    SearchService,
    SearchWithContextOutcome,
)
from archon_search.services.service_error import (
    ServiceError,
    ServiceErrorKind,
)
from tests._cold_model_builds import install_cold_reranker_build
from tests._hyde_stubs import stub_hyde_generator
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_COLLECTION = "swc-docs"
_CALLER = AuthIdentity(namespace=DEFAULT_NAMESPACE, admin=True)
_PARAGRAPHS = 12
_WORDS_PER_PARAGRAPH = 450
_QUERY = "keyword0 keyword5 keyword9"
_COLD_LOAD_WAIT_SECONDS = 0.1
_COLD_CROSS_ENCODER_LOAD_SECONDS = 6.0
_REBOUND_INGEST_WARMUP_CEILING_SECONDS = 0.5
_CLIENT_BUDGET_SECONDS = 2.5
_SHORT_BUDGET_SECONDS = 3.0
_SLOW_FETCH_SECONDS = 30
_TOP_K = 3
_RERANKER_TOML = """
[database]
reranker_model = "Xenova/ms-marco-MiniLM-L-6-v2"
"""
_WINDOW = 2


def _document(path: Path) -> Path:
    paragraphs = [
        " ".join(f"keyword{index} word{n}" for n in range(_WORDS_PER_PARAGRAPH // 2)) for index in range(_PARAGRAPHS)
    ]
    path.write_text("\n\n".join(paragraphs), encoding="utf-8")
    return path


def _ingest(client: Any, api_key: str, tmp_path: Path, *, name: str = "doc.txt", **extra: Any) -> None:
    ingest_file_via_path(client, _COLLECTION, str(_document(tmp_path / name)), api_key=api_key, **extra)


def _command(**overrides: Any) -> SearchWithContextCommand:
    fields: dict[str, Any] = {"query": _QUERY, "collection": _COLLECTION, "context_window": _WINDOW}
    fields.update(overrides)
    return SearchWithContextCommand(**fields)


def _run(client: Any, command: SearchWithContextCommand, caller: AuthIdentity = _CALLER) -> SearchWithContextOutcome:
    service = build_search_service_from_state(client.app.state)
    return client.portal.call(service.search_with_context, command, caller)


def _failure(client: Any, command: SearchWithContextCommand, service: SearchService | None = None) -> ServiceError:
    service = service if service is not None else build_search_service_from_state(client.app.state)
    with pytest.raises(ServiceError) as caught:
        client.portal.call(service.search_with_context, command, _CALLER)
    return caught.value


def _index(chunk: Any) -> int:
    return int(chunk.chunk_id.split("-")[-1])


def test_swc_neighbours_are_same_document_ordered_and_exclude_the_hit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S3."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        _ingest(client, api_key, tmp_path, name="other.txt")

        outcome = _run(client, _command(top_k=_TOP_K))

        assert 0 < len(outcome.results) <= _TOP_K
        assert any(hit.context_before or hit.context_after for hit in outcome.results)
        for hit in outcome.results:
            centre = _index(hit.result)
            before, after = hit.context_before, hit.context_after
            assert all(chunk.doc_id == hit.result.doc_id for chunk in (*before, *after))
            assert [_index(c) for c in before] == sorted(_index(c) for c in before)
            assert [_index(c) for c in after] == sorted(_index(c) for c in after)
            assert all(_index(c) < centre for c in before)
            assert all(_index(c) > centre for c in after)
            assert all(centre - _WINDOW <= _index(c) <= centre + _WINDOW for c in (*before, *after))


def test_swc_neighbour_the_caller_may_not_read_is_dropped_silently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10: the hit stays, ``acl_filtered`` is unchanged and nothing reports the drop."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        baseline = _run(client, _command(top_k=1))
        store = client.app.state.pipeline.store
        real_fetch = store.fetch_adjacent_chunks

        async def restricted_fetch(*args: Any, **kwargs: Any) -> list[ChunkRecord]:
            chunks = await real_fetch(*args, **kwargs)
            chunks[0].acl = ["someone-else"]
            return chunks

        monkeypatch.setattr(store, "fetch_adjacent_chunks", restricted_fetch)
        restricted = _run(client, _command(top_k=1), AuthIdentity(namespace=DEFAULT_NAMESPACE, admin=False))

        (base_hit,), (hit,) = baseline.results, restricted.results
        assert hit.result.chunk_id == base_hit.result.chunk_id
        base_ids = {c.chunk_id for c in (*base_hit.context_before, *base_hit.context_after)}
        ids = {c.chunk_id for c in (*hit.context_before, *hit.context_after)}
        assert len(ids) == len(base_ids) - 1 and ids < base_ids
        assert restricted.acl_filtered == baseline.acl_filtered


def test_swc_scope_filter_narrows_hits_but_not_neighbours(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S29: neighbours stay ACL-filtered only."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        ingest_file_via_path(
            client, _COLLECTION, str(_document(tmp_path / "a.txt")), api_key=api_key
        )
        _scoped_ingest(client, api_key, tmp_path / "alice.txt", "user:alice")
        _scoped_ingest(client, api_key, tmp_path / "bob.txt", "user:bob")
        store = client.app.state.pipeline.store
        real_fetch = store.fetch_adjacent_chunks

        async def foreign_scope_fetch(*args: Any, **kwargs: Any) -> list[ChunkRecord]:
            chunks = await real_fetch(*args, **kwargs)
            chunks[0].scopes = ["user:bob"]
            return chunks

        monkeypatch.setattr(store, "fetch_adjacent_chunks", foreign_scope_fetch)
        everyone = _run(client, _command(top_k=_TOP_K * 3))
        narrowed = _run(client, _command(top_k=_TOP_K * 3, scope_filter="user:alice"))

        assert {h.result.source_path for h in narrowed.results} < {h.result.source_path for h in everyone.results}
        assert not any(h.result.source_path.endswith("bob.txt") for h in narrowed.results)
        kept = [c for h in narrowed.results for c in (*h.context_before, *h.context_after)]
        assert kept and any(c.scopes == ["user:bob"] for c in kept)


def _scoped_ingest(client: Any, api_key: str, path: Path, scope: str) -> None:
    resp = client.post(
        "/ingest",
        json={"collection": _COLLECTION, "path": str(_document(path)), "chunk_scopes": [scope]},
        headers={"Authorization": f"Bearer {api_key}"},
    )
    assert resp.status_code == 202, resp.text
    from tests.integration.conftest import wait_for_job_done

    wait_for_job_done(client, resp.json()["job_id"], what="scoped ingest")


def test_swc_unknown_invalid_or_foreign_namespace_collection_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S16: an invalid name never reaches the store."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        pipeline = client.app.state.pipeline
        lookup = AsyncMock(wraps=pipeline.get_collection_meta)
        monkeypatch.setattr(pipeline, "get_collection_meta", lookup)

        assert _failure(client, _command(collection="bad name!")).kind is ServiceErrorKind.NOT_FOUND
        lookup.assert_not_called()
        assert _failure(client, _command(collection="no-such-collection")).kind is ServiceErrorKind.NOT_FOUND
        foreign = AuthIdentity(namespace="another-tenant", admin=False)
        with pytest.raises(ServiceError) as caught:
            client.portal.call(build_search_service_from_state(client.app.state).search_with_context, _command(), foreign)
        assert caught.value.kind is ServiceErrorKind.NOT_FOUND


def test_swc_meta_lookup_failure_is_metadata_store_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S17."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        boom = RuntimeError("lancedb is down")
        monkeypatch.setattr(client.app.state.pipeline, "get_collection_meta", AsyncMock(side_effect=boom))

        failure = _failure(client, _command())

        assert failure.kind is ServiceErrorKind.METADATA_STORE_ERROR
        assert failure.__cause__ is boom


def _stub_cache_service(client: Any, cache: Any, **generators: Any) -> SearchService:
    state = client.app.state
    return SearchService(state.pipeline, state.config, embedder_cache=cache, **generators)


def test_swc_cold_embedder_answers_keyword_only_and_still_returns_neighbours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S18: the loader is not cancelled."""
    monkeypatch.setattr(search_service_module, "_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS", _COLD_LOAD_WAIT_SECONDS)
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        release = asyncio.Event()
        loads: list[asyncio.Future[Any]] = []

        async def slow_load(_model: str) -> Any:
            await release.wait()
            return MagicMock()

        cache = MagicMock()
        cache.get_or_load = lambda model: loads.append(asyncio.ensure_future(slow_load(model))) or loads[-1]
        service = _stub_cache_service(client, cache)
        spy = AsyncMock(wraps=client.app.state.pipeline.search_with_context)
        monkeypatch.setattr(client.app.state.pipeline, "search_with_context", spy)

        outcome = client.portal.call(service.search_with_context, _command(top_k=1), _CALLER)

        (hit,) = outcome.results
        assert hit.context_before or hit.context_after
        assert spy.await_args.kwargs["fts_only"] is True
        (load,) = loads
        assert not load.cancelled() and not load.done()
        client.portal.call(release.set)
        client.portal.call(asyncio.sleep, 0)


def test_swc_cold_cross_encoder_answers_unreranked_within_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S19."""
    import time

    monkeypatch.setattr(
        "archon_search.services.job_warmup.JOB_WARMUP_WAIT_SECONDS", _REBOUND_INGEST_WARMUP_CEILING_SECONDS
    )
    install_cold_reranker_build(monkeypatch, _COLD_CROSS_ENCODER_LOAD_SECONDS)
    with make_real_app(tmp_path, monkeypatch, toml_content=_RERANKER_TOML) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        assert not client.app.state.pipeline.reranker_is_warm

        started = time.monotonic()
        outcome = _run(client, _command(top_k=1))
        elapsed = time.monotonic() - started

        (hit,) = outcome.results
        assert elapsed < _CLIENT_BUDGET_SECONDS
        assert hit.result.reranker_score is None
        assert hit.context_before or hit.context_after


def test_swc_stub_cache_raising_embedder_not_ready_answers_that_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S25: the real cache's 120 s wait is pre-empted by the 0.5 s bound, so only a stub cache can raise it."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        cache = MagicMock()
        cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))

        failure = _failure(client, _command(), _stub_cache_service(client, cache))

        assert failure.kind is ServiceErrorKind.EMBEDDER_NOT_READY


def test_swc_search_plus_neighbour_fetch_beyond_the_budget_is_timeout_with_nothing_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S23: ONE budget covers the search and the neighbour fetch together; the fetch is cancelled with it."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        store = client.app.state.pipeline.store
        fetch_started: list[bool] = []
        fetch_cancelled: list[bool] = []

        async def slow_fetch(*_args: Any, **_kwargs: Any) -> list[ChunkRecord]:
            fetch_started.append(True)
            try:
                await asyncio.sleep(_SLOW_FETCH_SECONDS)
            except asyncio.CancelledError:
                fetch_cancelled.append(True)
                raise
            return []

        monkeypatch.setattr(store, "fetch_adjacent_chunks", slow_fetch)
        monkeypatch.setattr(search_service_module, "_SEARCH_TIMEOUT_SECONDS", _SHORT_BUDGET_SECONDS)

        failure = _failure(client, _command())

        assert failure.kind is ServiceErrorKind.TIMEOUT
        assert fetch_started == [True]
        assert fetch_cancelled == [True]


def test_swc_hyde_is_skipped_on_a_cold_embedder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S20: the generator is never called; the answer is keyword-only with ``hyde_applied`` false."""
    monkeypatch.setattr(search_service_module, "_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS", _COLD_LOAD_WAIT_SECONDS)
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        release = asyncio.Event()
        loads: list[asyncio.Future[Any]] = []

        async def slow_load(_model: str) -> Any:
            await release.wait()
            return MagicMock()

        cache = MagicMock()
        cache.get_or_load = lambda model: loads.append(asyncio.ensure_future(slow_load(model))) or loads[-1]
        generator = stub_hyde_generator(return_value=[0.1, 0.2])
        client.app.state.config.hyde.enabled = True
        service = _stub_cache_service(client, cache, hyde_generator=generator)

        spy = AsyncMock(wraps=client.app.state.pipeline.search_with_context)
        monkeypatch.setattr(client.app.state.pipeline, "search_with_context", spy)
        try:
            outcome = client.portal.call(service.search_with_context, _command(top_k=1, hyde=True), _CALLER)

            assert outcome.results
            assert outcome.hyde_applied is False
            assert outcome.expansion_warning == HYDE_EXPANSION_FAILED_WARNING
            assert spy.await_args.kwargs["fts_only"] is True
            assert spy.await_args.kwargs["query_vector"] is None
            generator.generate.assert_not_called()
        finally:
            client.portal.call(release.set)
            client.portal.call(asyncio.sleep, 0)
