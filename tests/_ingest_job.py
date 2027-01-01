"""Run the ingest job task of one request the way the server does: through ``ServerCollectionRuntime``."""
from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

from starlette.datastructures import State

from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.store import JobStore
from archon_search.server._collection_runtime import ServerCollectionRuntime
from archon_search.server.routes_jobs import (
    IngestRequest,
    _ingest_command,
    _track_background_task,
)
from archon_search.services.collection_runtime import JobIngest
from archon_search.services.ingest_command import ResolvedIngest


async def run_ingest_job_of(
    job_id: str,
    store: JobStore,
    body: IngestRequest,
    namespace: str = DEFAULT_NAMESPACE,
    pipeline_fn: Callable[..., Any] | None = None,
    held_lock: asyncio.Lock | None = None,
    resolved_path: str | None = None,
    **deps: Any,
) -> None:
    """*deps* are ``search_store``, ``embedder_cache``, ``pipeline`` and ``config``; *pipeline_fn* is the
    ``ingest_pipeline`` test hook, *resolved_path* the resolution of ``body.path`` where it differs."""
    state = State({"job_store": store, "ingest_pipeline": pipeline_fn, "ingest_path_policy": MagicMock(), **deps})
    state.collection_runtime = ServerCollectionRuntime(state, track=functools.partial(_track_background_task, state))
    await state.collection_runtime.run_ingest(
        JobIngest(
            job_id,
            namespace,
            ResolvedIngest(_ingest_command(body), resolved_path or body.path),
            cancel_if_unstarted=False,
        ),
        held_lock,
    )
