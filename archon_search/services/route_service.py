"""``RouteService``: the one implementation of a collection route that every interface shares.

A route reads the caller's namespace collections through ``SearchPipeline.get_all_collections_meta`` (the namespace is the
boundary), keeps the configured pinned collections that exist in it (config order), builds **one**
:class:`~archon_search.router.MultiCollectionRouter` per call seeded with those collections (an empty list included, so the
router never fetches over HTTP) and the pipeline's global embedder, and asks it for the pre-context under the routing limit.
The listing, the router build and the wait run as one timed run: a ``TimeoutError`` anywhere in it is
``ROUTING_TIMED_OUT`` and any other exception is ``ROUTE_FAILED``; ``CancelledError`` and every other ``BaseException`` pass
through.  Every failure is a :class:`ServiceError`; nothing transport-specific is accepted or raised.

The service returns a :class:`RouteOutcome` (the four fields REST answers); each adapter renders its own wire schema from it.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from archon_search.constants import ROUTING_TIMEOUT_SECONDS as _ROUTING_TIMEOUT_SECONDS
from archon_search.embedder import Embedder, ModelEmbedder
from archon_search.router import MultiCollectionRouter
from archon_search.services.route_command import RouteCommand, normalize_route_command
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.sync import path_to_collection_name

if TYPE_CHECKING:
    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.authz import AuthIdentity


@dataclass(frozen=True, slots=True)
class RouteOutcome:
    """What a route leaves the adapter with: REST's four response fields.

    ``pre_context`` is the ``<search_collections>`` block, or ``None`` when no decomposer is needed;
    ``decomposer_invoked`` says whether the block was built for one.
    """

    pre_context: str | None
    pinned_names: list[str]
    routable_names: list[str]
    decomposer_invoked: bool


def _build_router(
    config: SearchConfig,
    shortlist_size: int,
    embedder: Embedder | None = None,
    initial_metadata: list[CollectionMeta] | None = None,
) -> MultiCollectionRouter:
    """Build a MultiCollectionRouter from config. Extracted for test injection.

    ``initial_metadata`` seeds the router's collection cache so it ranks over the
    caller's namespace-scoped meta rows directly instead of issuing a self-call
    HTTP fetch (which posts to the bare REST root, not ``/mcp``, and returns []).
    """
    if embedder is None:
        backend = ModelEmbedder(config.embedding_model, device=config.device)
        embedder = Embedder(backend)
    search_url = f"http://{config.host}:{config.port}"
    return MultiCollectionRouter(
        search_url=search_url,
        embedder=embedder,
        shortlist_size=shortlist_size,
        confidence_threshold=config.routing_confidence_threshold,
        embedding_model=config.embedding_model,
        initial_metadata=initial_metadata,
        strategy=config.routing_strategy,
        description_weight=config.routing_description_weight,
    )


class RouteService:
    """Runs a route for a resolved caller.  One class and one code path; each adapter builds its own instance."""

    def __init__(self, pipeline: SearchPipeline, config: SearchConfig) -> None:
        self._pipeline = pipeline
        self._config = config

    async def route(self, command: RouteCommand, caller: AuthIdentity) -> RouteOutcome:
        """Route *command*'s query inside *caller*'s namespace.

        Raises :class:`ServiceError`: ``VALIDATION`` for a blank query or ``slots`` below one, ``ROUTING_TIMED_OUT`` for a
        ``TimeoutError`` anywhere in the run, ``ROUTE_FAILED`` for any other exception (attached as ``__cause__``, never
        copied into the detail).
        """
        normalized = normalize_route_command(command)
        try:
            return await self._run(normalized, caller.namespace)
        except TimeoutError as exc:
            raise ServiceError(ServiceErrorKind.ROUTING_TIMED_OUT) from exc
        except Exception as exc:
            raise ServiceError(ServiceErrorKind.ROUTE_FAILED) from exc

    async def _run(self, command: RouteCommand, namespace: str) -> RouteOutcome:
        shortlist_size = command.slots if command.slots is not None else self._config.routing_shortlist_size
        # Already namespace-filtered, which is the collection-level ACL boundary: routing never sees another tenant's.
        namespace_meta = await self._pipeline.get_all_collections_meta(namespace)
        namespace_names = {meta.name for meta in namespace_meta}
        # Seeded with the namespace's meta rows so collections created by single-file ingest (meta row only, never a
        # config path) are visible; without the seed the router would fetch over HTTP and get nothing.
        col_router = _build_router(
            self._config,
            shortlist_size,
            embedder=self._pipeline.global_embedder,
            initial_metadata=namespace_meta,
        )
        all_pinned = [path_to_collection_name(path) for path in self._config.pinned_collections]
        pinned_names = [name for name in all_pinned if name in namespace_names]
        pre_context = await asyncio.wait_for(
            col_router.get_pre_context(
                query=command.query,
                pinned_names=pinned_names,
                available_slots=shortlist_size,
            ),
            timeout=_ROUTING_TIMEOUT_SECONDS,
        )
        return RouteOutcome(
            pre_context=pre_context,
            pinned_names=pinned_names,
            routable_names=list(col_router.last_routable_names),
            decomposer_invoked=col_router.decomposer_was_invoked,
        )
