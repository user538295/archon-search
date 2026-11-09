"""POST /explain endpoint handler (A4).

The request and response schemas live in ``server/schemas.py``; adding fields there is a public-contract
change.
They all use ``extra="forbid"``: ``/explain`` is a new endpoint with no legacy clients, so rejecting unknown
fields makes contract violations loud rather than silent — desirable for a debug endpoint.
"""
from __future__ import annotations

import logging
import time
from contextlib import ExitStack
from time import monotonic

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from archon_search.config import resolve_active_model
from archon_search.constants import (
    SEARCH_TIMEOUT_SECONDS as _SEARCH_TIMEOUT_SECONDS,
)
from archon_search.observability import bind_stage_recorder
from archon_search.observability import correlation_id as _correlation_id
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
    CollectionNotFoundError,
    ExplainStageError,
    FanoutTimeoutError,
    GraphCommunitiesNotBuiltError,
    MetadataLookupError,
)
from archon_search.router import MultiCollectionRouter
from archon_search.server.schemas import (
    CodedErrorDetail,
    ErrorDetail,
    ExplainRequest,
    ExplainResponse,
    RoutingCandidate,
    RoutingExplain,
    route_422_response,
)
from archon_search.services.request_hyde import RequestHyDE
from archon_search.services.service_error import (
    COLLECTION_NOT_FOUND_DETAIL,
    EXPLAIN_FAILED_DETAIL,
    GRAPH_COMMUNITIES_NOT_BUILT_CODE,
    INVALID_SCOPE_FILTER_CODE,
    ROUTING_UNAVAILABLE_CODE,
    ROUTING_UNAVAILABLE_DETAIL,
    fanout_exceeded_detail,
    top_k_exceeded_detail,
)
from archon_search.services.validators import (
    validate_scope_filter as _check_scope_filter,
)
from archon_search.telemetry.entry import TelemetryEntry

logger = logging.getLogger(__name__)

router = APIRouter()

# OpenAPI ``500`` description: only the failures this route catches answer the JSON ``detail``;
# anything it does not catch is a plain-text ``500`` — e.g. an embedder load failure. The one
# exception is ``EmbedderNotReadyError``: the app-wide handler (server/app.py) answers it as a JSON ``503``.
_EXPLAIN_500_DESCRIPTION = (
    "JSON `detail` for a pipeline-stage failure (`<stage> error: <ExceptionType>`) or a failed "
    f"HyDE resolution or pipeline call (`{EXPLAIN_FAILED_DETAIL}`); see the server log for details. "
    "Any other failure (e.g. loading the collection's embedder failing for a reason other than "
    "the embedder not being ready yet) is a plain-text 500."
)


@router.post(
    "/explain",
    response_model=ExplainResponse,
    responses={
        400: {
            "model": CodedErrorDetail,
            "description": f"`scope_filter` is syntactically invalid (code `{INVALID_SCOPE_FILTER_CODE}`)",
        },
        404: {"model": ErrorDetail, "description": "Collection not found, or no collection to route to"},
        422: route_422_response(),
        500: {"model": ErrorDetail, "description": _EXPLAIN_500_DESCRIPTION},
        503: {"model": ErrorDetail},
        504: {"model": ErrorDetail, "description": "Multi-collection fan-out timed out"},
    },
)
async def explain_endpoint(body: ExplainRequest, request: Request) -> ExplainResponse | JSONResponse:
    """Return the per-stage retrieval/reranking trace for a query, plus the
    routing decision when no collection is pinned.

    503 is reserved for meta-lookup / router failures (mirrors A3's /search
    taxonomy); pipeline-stage failures (store / reranker) surface as 500 with a
    stage-specific detail. The query is never echoed in the response or telemetry.
    """
    start = monotonic()
    pipeline = request.app.state.pipeline
    config = request.app.state.config
    writer = getattr(request.app.state, "telemetry_writer", None)
    ns: str = request.state.namespace
    timings_enabled: bool = getattr(getattr(config, "observability", None), "stage_timings_enabled", False)

    def _emit_ok(
        collection: str,
        result_count: int,
        rag_fusion_applied: bool | None = None,
        rag_fusion_queries_used: int | None = None,
    ) -> None:
        if writer is None:
            return
        try:
            writer.enqueue(
                TelemetryEntry.from_explain_result(
                    collection=collection,
                    result_count=result_count,
                    latency_ms=(monotonic() - start) * 1000.0,
                    correlation_id=_correlation_id.get(),
                    rag_fusion_applied=rag_fusion_applied,
                    rag_fusion_queries_used=rag_fusion_queries_used,
                )
            )
        except Exception as tel_exc:  # noqa: BLE001 — telemetry must never break the request; failure is logged
            logger.warning("telemetry enqueue failed: %s", type(tel_exc).__name__)

    def _emit_err() -> None:
        if writer is None:
            return
        try:
            writer.enqueue(
                TelemetryEntry.from_error(
                    endpoint="explain",
                    status="internal_error",
                    error_kind="other",
                    latency_ms=(monotonic() - start) * 1000.0,
                    correlation_id=_correlation_id.get(),
                )
            )
        except Exception as tel_exc:  # noqa: BLE001 — telemetry must never break the request; failure is logged
            logger.warning("telemetry enqueue failed: %s", type(tel_exc).__name__)

    # Config-wired fanout and top_k validation (moved from Pydantic layer).
    if body.collections is not None and len(body.collections) > config.max_fanout:
        return JSONResponse(
            {"detail": fanout_exceeded_detail(config.max_fanout)},
            status_code=422,
        )
    if body.top_k > config.top_k_max:
        return JSONResponse(
            {"detail": top_k_exceeded_detail(body.top_k, config.top_k_max)},
            status_code=422,
        )

    # scope_filter syntax guard (400, not 422 — invalid input, not server-state conflict)
    scope_filter_err = _check_scope_filter(body.scope_filter)
    if scope_filter_err is not None:
        return JSONResponse(
            {"detail": {"code": INVALID_SCOPE_FILTER_CODE, "message": scope_filter_err}},
            status_code=400,
        )

    # scope_filter + graph_mode are mutually exclusive (graph paths bypass scope predicates)
    if body.scope_filter is not None and body.graph_mode is not None:
        return JSONResponse(
            {"detail": "scope_filter is not supported with graph_mode"},
            status_code=422,
        )

    # graph_mode guard: require [graph] enabled=true (matching /search pattern)
    if body.graph_mode is not None and not config.graph.enabled:
        return JSONResponse(
            {"detail": "graph_mode requires [graph] enabled=true in server config"},
            status_code=422,
        )

    # graph_mode + multi-collection fanout is not supported in E1c (S14)
    if body.graph_mode is not None and body.collections is not None:
        return JSONResponse(
            {"detail": "graph_mode is not supported with multi-collection fanout; use a single collection"},
            status_code=422,
        )

    routing: RoutingExplain | None = None
    rag_fusion_gen = getattr(request.app.state, "rag_fusion_generator", None)
    request_hyde = RequestHyDE.for_request(
        body.query,
        requested=body.hyde,
        rag_fusion=body.rag_fusion,
        rag_fusion_enabled=config.rag_fusion.enabled,
        graph_mode=body.graph_mode,
        generator=getattr(request.app.state, "hyde_generator", None),
        config=config.hyde,
        timeout=_SEARCH_TIMEOUT_SECONDS,
    )

    with ExitStack() as stack:
        recorder = stack.enter_context(bind_stage_recorder()) if timings_enabled else None
        t0 = time.perf_counter()

        if body.collections is not None:
            # Multi-collection fan-out path (B3). Routing is bypassed; the pipeline
            # resolves scope/exclusions and merges legs into a single reranked pool.
            # It embeds with the global embedder and excludes every collection pinned
            # to another model (embedding_model_mismatch), so HyDE embeds with it too.
            try:
                # pipeline.explain has no FTS-only degrade: its retrieval embeds on the
                # serving model however cold, so HyDE embeds too (embedder_warm=True) and
                # the build is waited on once, by whichever embeds first (C2-I-1).
                hyde_outcome = await request_hyde.resolve(pipeline.global_embedder, embedder_warm=True)
                result = await pipeline.explain(
                    body.query,
                    collections=body.collections,
                    top_k=body.top_k,
                    rerank=body.rerank,
                    namespace=ns,
                    query_vector=hyde_outcome.vector,
                    embedder=None,
                    rag_fusion=body.rag_fusion,
                    rag_fusion_generator=rag_fusion_gen,
                    rag_fusion_config=config.rag_fusion,
                    scope_filter=body.scope_filter,
                )
            except GraphCommunitiesNotBuiltError as exc:
                # Defensive: the S14 guard above prevents graph_mode+collections from
                # reaching this path, and the multi-collection call does not currently
                # pass graph_mode. This handler is required by the BE-5 spec to mirror
                # the dual-handler pattern in routes_search.py and will become active
                # when graph_mode is wired to the multi-collection path in a later ticket.
                return JSONResponse(
                    {"detail": {"code": GRAPH_COMMUNITIES_NOT_BUILT_CODE, "message": str(exc)}}, status_code=422
                )
            except CollectionNotFoundError:
                return JSONResponse({"detail": COLLECTION_NOT_FOUND_DETAIL}, status_code=404)
            except MetadataLookupError:
                logger.exception("multi-collection explain: metadata lookup failed")
                _emit_err()
                return JSONResponse(
                    {"detail": METADATA_STORE_UNAVAILABLE_DETAIL, "code": METADATA_STORE_UNAVAILABLE_CODE},
                    status_code=503,
                )
            except FanoutTimeoutError:
                _emit_err()
                return JSONResponse({"detail": "Search timed out"}, status_code=504)
            except ExplainStageError as exc:
                logger.warning("explain stage %s failed: %s", exc.stage, exc.original, exc_info=exc.original)
                _emit_err()
                return JSONResponse(
                    {"detail": f"{exc.stage} error: {type(exc.original).__name__}"}, status_code=500
                )
            except Exception:
                logger.exception("multi-collection explain failed")
                _emit_err()
                return JSONResponse({"detail": EXPLAIN_FAILED_DETAIL}, status_code=500)

            if recorder is not None:
                recorder.record_total(t0)
                logger.info(
                    "stage timings",
                    extra={
                        "event_type": "stage_timings",
                        "correlation_id": _correlation_id.get(),
                        "endpoint": "explain",
                        "collection": "",
                        "stage_timings_ms": recorder.stage_timings_ms,
                    },
                )

            stage_timings = recorder.stage_timings_ms if recorder is not None else None
            response = ExplainResponse.from_pipeline_result(
                rerank=body.rerank, collection="", routing=None, result=result,
                embedding_model=config.embedding_model,
                hyde_applied=hyde_outcome.applied,
                stage_timings_ms=stage_timings,
                rag_fusion_applied=result.rag_fusion_applied,
                rag_fusion_queries_used=result.rag_fusion_queries_used,
                rag_fusion_attempted=result.rag_fusion_attempted,
                rag_fusion_failure_reason=result.rag_fusion_failure_reason,
                rag_fusion_sub_query_results=result.rag_fusion_sub_query_results,
                graph_mode_applied=result.graph_mode_applied,
                ppr_entities_matched=result.ppr_entities_matched,
            )
            _emit_ok(
                "",
                len(response.results),
                rag_fusion_applied=result.rag_fusion_applied,
                rag_fusion_queries_used=result.rag_fusion_queries_used,
            )
            result_dict = response.model_dump(mode="json")
            if stage_timings is None:
                result_dict.pop("stage_timings_ms", None)
            return JSONResponse(content=result_dict, status_code=200)

        active_model: str = config.embedding_model
        if body.collection is not None:
            try:
                meta = await pipeline.get_collection_meta(body.collection, namespace=ns)
            except Exception as exc:
                logger.exception("explain: meta lookup failed for %r: %s", body.collection, type(exc).__name__)
                _emit_err()
                return JSONResponse(
                    {"detail": METADATA_STORE_UNAVAILABLE_DETAIL, "code": METADATA_STORE_UNAVAILABLE_CODE},
                    status_code=503,
                )
            if meta is None:
                return JSONResponse({"detail": COLLECTION_NOT_FOUND_DETAIL}, status_code=404)
            chosen = body.collection
            active_model = resolve_active_model(meta, config)
        else:
            try:
                all_meta = await pipeline.get_all_collections_meta(namespace=ns)
            except Exception as exc:
                logger.exception("explain: meta lookup failed: %s", type(exc).__name__)
                _emit_err()
                return JSONResponse(
                    {"detail": METADATA_STORE_UNAVAILABLE_DETAIL, "code": METADATA_STORE_UNAVAILABLE_CODE},
                    status_code=503,
                )
            if not all_meta:
                return JSONResponse({"detail": "no collections available"}, status_code=404)
            # all_meta is already namespace-filtered, which IS the collection-level ACL
            # boundary in this codebase: a caller only ever sees collections in its own
            # namespace, so disallowed collections can never leak into routing.candidates.
            try:
                routing_vector = await pipeline.global_embedder.embed_one(body.query)
                col_router = MultiCollectionRouter(
                    search_url=f"http://{config.host}:{config.port}",
                    embedder=pipeline.global_embedder,
                    shortlist_size=config.routing_shortlist_size,
                    confidence_threshold=config.routing_confidence_threshold,
                    embedding_model=config.embedding_model,
                )
                ranked = col_router.rank_with_scores(routing_vector, all_meta)
            except Exception as exc:
                logger.exception("explain: routing failed: %s", type(exc).__name__)
                _emit_err()
                return JSONResponse(
                    {"detail": ROUTING_UNAVAILABLE_DETAIL, "code": ROUTING_UNAVAILABLE_CODE},
                    status_code=503,
                )
            # rank_with_scores returns every supplied collection, so ranked is non-empty.
            chosen_meta, chosen_score = ranked[0]
            chosen = chosen_meta.name
            active_model = resolve_active_model(chosen_meta, config)
            threshold = config.routing_confidence_threshold
            routing = RoutingExplain(
                invoked=True,
                chosen_collection=chosen,
                confidence_threshold=threshold,
                chosen_below_threshold=(chosen_score is None or chosen_score < threshold),
                candidates=[RoutingCandidate(collection=m.name, centroid_score=s) for m, s in ranked],
            )

        embedder_cache = getattr(request.app.state, "embedder_cache", None)
        if embedder_cache is not None:
            _embedder = await embedder_cache.get_or_load(active_model)
        else:
            logger.warning("explain: embedder_cache absent from app.state — falling back to global embedder")
            _embedder = pipeline.global_embedder

        try:
            # Resolved only now that the explained collection's embedder is known, so
            # the hypothesis lands in that collection's vector space. embedder_warm=True:
            # no FTS-only degrade here either (see the fan-out branch above).
            hyde_outcome = await request_hyde.resolve(_embedder, embedder_warm=True)
            result = await pipeline.explain(
                body.query,
                chosen,
                top_k=body.top_k,
                rerank=body.rerank,
                namespace=ns,
                query_vector=hyde_outcome.vector,
                embedder=_embedder,
                rag_fusion=body.rag_fusion,
                rag_fusion_generator=rag_fusion_gen,
                rag_fusion_config=config.rag_fusion,
                graph_mode=body.graph_mode,
                scope_filter=body.scope_filter,
            )
        except GraphCommunitiesNotBuiltError as exc:
            return JSONResponse(
                {"detail": {"code": GRAPH_COMMUNITIES_NOT_BUILT_CODE, "message": str(exc)}}, status_code=422
            )
        except ExplainStageError as exc:
            # Full original is logged server-side; the response detail is sanitized to
            # stage + exception type only — the original message could echo the query
            # (e.g. an FTS error), and the query must never leave the process.
            logger.warning("explain stage %s failed: %s", exc.stage, exc.original, exc_info=exc.original)
            _emit_err()
            return JSONResponse(
                {"detail": f"{exc.stage} error: {type(exc.original).__name__}"}, status_code=500
            )
        except Exception:
            logger.exception("explain failed for %r", chosen)
            _emit_err()
            return JSONResponse({"detail": EXPLAIN_FAILED_DETAIL}, status_code=500)

        if recorder is not None:
            recorder.record_total(t0)
            logger.info(
                "stage timings",
                extra={
                    "event_type": "stage_timings",
                    "correlation_id": _correlation_id.get(),
                    "endpoint": "explain",
                    "collection": chosen,
                    "stage_timings_ms": recorder.stage_timings_ms,
                },
            )

    stage_timings = recorder.stage_timings_ms if recorder is not None else None
    response = ExplainResponse.from_pipeline_result(
        rerank=body.rerank, collection=chosen, routing=routing, result=result,
        embedding_model=active_model,
        hyde_applied=hyde_outcome.applied,
        stage_timings_ms=stage_timings,
        rag_fusion_applied=result.rag_fusion_applied,
        rag_fusion_queries_used=result.rag_fusion_queries_used,
        rag_fusion_attempted=result.rag_fusion_attempted,
        rag_fusion_failure_reason=result.rag_fusion_failure_reason,
        rag_fusion_sub_query_results=result.rag_fusion_sub_query_results,
        graph_mode_applied=result.graph_mode_applied,
        ppr_entities_matched=result.ppr_entities_matched,
    )
    _emit_ok(
        chosen,
        len(response.results),
        rag_fusion_applied=result.rag_fusion_applied,
        rag_fusion_queries_used=result.rag_fusion_queries_used,
    )
    result_dict = response.model_dump(mode="json")
    if stage_timings is None:
        result_dict.pop("stage_timings_ms", None)
    return JSONResponse(content=result_dict, status_code=200)
