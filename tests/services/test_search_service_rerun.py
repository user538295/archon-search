"""A search repeated because a model switch crossed it stays one request: one budget, one stage-timings record."""

from __future__ import annotations

import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.pipeline import SearchPipelineResult, SearchWithContextResult
from archon_search.services import search_service as search_service_module
from archon_search.services.authz import AuthIdentity
from archon_search.services.search_command import (
    SearchCommand,
    SearchWithContextCommand,
)
from archon_search.services.search_service import SearchService
from tests._hyde_stubs import stub_hyde_generator

_CALLER = AuthIdentity(namespace="tenant", admin=False)
_COL = "docs"
_BUDGET = 30.0
_FIRST_ATTEMPT_SECONDS = 20.0


def _service(*, stage_timings: bool = False, **kwargs: Any) -> tuple[SearchService, MagicMock]:
    pipeline = MagicMock()
    pipeline.global_embedder = MagicMock(is_warm=True, embed_one=AsyncMock(return_value=[0.1]))
    pipeline.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name=_COL, namespace=_CALLER.namespace, active_embedding_model="m")
    )
    pipeline.warmup_models = AsyncMock(return_value=True)
    config = SearchConfig()
    config.observability.stage_timings_enabled = stage_timings
    return SearchService(pipeline, config, **kwargs), pipeline


def _crossed_once(service: SearchService, result: Any, before_switch: Callable[[], None] = lambda: None) -> AsyncMock:
    """A pipeline call whose first run is crossed by a whole switch of the collection."""
    calls = 0

    async def run(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            before_switch()
            with service._pipeline.store.model_switch._running(_COL):
                pass
        return result

    return AsyncMock(side_effect=run)


_EMPTY = SearchPipelineResult(results=[], acl_filtered=False)
_PATHS = {
    "single": ("search", SearchCommand(query="q", collection=_COL, hyde=True), _EMPTY),
    "multi": ("search_many", SearchCommand(query="q", collections=(_COL,)), _EMPTY),
    "with-context": (
        "search_with_context",
        SearchWithContextCommand(query="q", collection=_COL, context_window=1),
        SearchWithContextResult(results=[], pipeline_result=_EMPTY),
    ),
}


async def _run(service: SearchService, command: SearchCommand | SearchWithContextCommand) -> None:
    if isinstance(command, SearchCommand):
        await service.search(command, _CALLER)
    else:
        await service.search_with_context(command, _CALLER)


@pytest.mark.parametrize("path", _PATHS)
async def test_rerun_getsOnlyTheTimeLeftOfTheRequestsBudget(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    method, command, result = _PATHS[path]
    service, pipeline = _service(hyde_generator=stub_hyde_generator())
    clock = [100.0]
    monkeypatch.setattr(search_service_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    budgets: list[float] = []
    hyde_budgets: list[float] = []
    real_within, real_hyde = search_service_module.run_within_budget, search_service_module.resolve_hyde

    async def within(coro: Any, *, timeout: float) -> Any:
        budgets.append(timeout)
        return await real_within(coro, timeout=timeout)

    async def hyde(*args: Any, **kwargs: Any) -> Any:
        hyde_budgets.append(kwargs["timeout"])
        return await real_hyde(*args, **kwargs)

    monkeypatch.setattr(search_service_module, "run_within_budget", within)
    monkeypatch.setattr(search_service_module, "resolve_hyde", hyde)

    def spend() -> None:
        clock[0] += _FIRST_ATTEMPT_SECONDS

    setattr(pipeline, method, _crossed_once(service, result, spend))

    await _run(service, command)

    assert budgets == [_BUDGET, _BUDGET - _FIRST_ATTEMPT_SECONDS]
    if path == "single":  # the repeat's HyDE call is paid from the same budget
        assert hyde_budgets == [_BUDGET, _BUDGET - _FIRST_ATTEMPT_SECONDS]


@pytest.mark.parametrize("path", ["single", "with-context"])
@pytest.mark.parametrize("first_attempt_fails", [False, True], ids=["dropped-result", "dropped-failure"])
async def test_rerun_logsOneStageTimingsRecordForTheRequest(
    path: str, first_attempt_fails: bool, caplog: pytest.LogCaptureFixture
) -> None:
    method, command, result = _PATHS[path]
    service, pipeline = _service(stage_timings=True, hyde_generator=stub_hyde_generator())
    call = _crossed_once(service, result)
    if first_attempt_fails:
        crossed = call.side_effect
        calls = 0

        async def fail_first(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            value = await crossed(*args, **kwargs)
            if calls == 1:
                raise RuntimeError("half-switched table")
            return value

        call.side_effect = fail_first
    setattr(pipeline, method, call)
    caplog.set_level(logging.INFO, logger=search_service_module.__name__)

    await _run(service, command)

    assert call.await_count == 2
    assert len([r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"]) == 1
