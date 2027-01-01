"""The server state the MCP ingest tools build their service from, around a mocked pipeline."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from starlette.datastructures import State

from archon_search.config import SearchConfig
from archon_search.ingest_path_policy import ingest_path_policy
from archon_search.server._ingest_admission import reserve_ingest_slot


@asynccontextmanager
async def _writer(*_args: Any) -> Any:
    yield


def mocked_store() -> MagicMock:
    """A store that holds no collection and grants every write."""
    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=None)
    store.collection_writer = _writer
    return store


def ingest_app_state(pipeline: Any, config: SearchConfig | None = None, **fields: Any) -> State:
    """An ``app_state`` for ``create_app`` that embeds with *pipeline*'s global embedder; *fields* replace any of its members."""
    config = config if config is not None else SearchConfig()
    # Built only when none is given: it resolves the key file, which a test may have pointed somewhere unusable.
    path_policy = fields.pop("ingest_path_policy", None) or ingest_path_policy(config)
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=getattr(pipeline, "_global_embedder", None))
    state = State(
        {
            "search_store": mocked_store(),
            "pipeline": pipeline,
            "config": config,
            "embedder_cache": embedder_cache,
            "ingest_path_policy": path_policy,
            "_background_tasks": set(),
        }
    )
    state.collection_runtime = MagicMock(reserve_ingest_slot=lambda: reserve_ingest_slot(state))
    for name, value in fields.items():
        setattr(state, name, value)
    return state
