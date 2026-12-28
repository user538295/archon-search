"""Characterization tests for POST /route (04-ROUTE BE-1).

Pins the REST behaviour of ``POST /route`` through its HTTP surface (S7, S8, S13, S14, S16, S18, S20, S21, S23, S24).
The tests were written first, against the handler as it was before ``RouteService`` existed, and run unchanged against
the adapter and the service now; the patch target is the service's module-level seam (``route_service._build_router``).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.store import JobStore
from archon_search.server.app import create_app
from archon_search.telemetry.entry import TelemetryEntry
from archon_search.telemetry.writer import TelemetryWriter

_BUILD_ROUTER = "archon_search.services.route_service._build_router"
_PLAIN_500_BODY = "Internal Server Error"
_PLAIN_500_CONTENT_LENGTH = str(len(_PLAIN_500_BODY))
_ROUTE_FIELDS = {"pre_context", "pinned_names", "routable_names", "decomposer_invoked"}


class _FakeColRouter:
    """Stand-in for ``MultiCollectionRouter``: records the keyword arguments of each call."""

    def __init__(
        self,
        *,
        pre_context: str | None = "ctx",
        routable: list[str] | None = None,
        decomposer: bool = False,
        raise_on_get: BaseException | None = None,
    ) -> None:
        self._pre_context = pre_context
        self.last_routable_names: list[str] = routable or []
        self.decomposer_was_invoked: bool = decomposer
        self._raise = raise_on_get
        self.get_pre_context_calls: list[dict[str, Any]] = []

    async def get_pre_context(self, **kwargs: Any) -> str | None:
        self.get_pre_context_calls.append(kwargs)
        if self._raise is not None:
            raise self._raise
        return self._pre_context


def _make_app(
    *,
    writer: TelemetryWriter | None = None,
    all_meta: list[CollectionMeta] | None = None,
    pinned: list[str] | None = None,
    stage_timings: bool = False,
    embedder: object | None = None,
    db_path: Path | None = None,
) -> FastAPI:
    """Bare app with only the route router, a mocked pipeline and a fixed namespace."""
    from archon_search.server.middleware_context import RequestContextMiddleware
    from archon_search.server.routes_route import router

    config = SearchConfig()
    config.observability.stage_timings_enabled = stage_timings
    if pinned is not None:
        config.pinned_collections = pinned
        config.db_path = str(db_path)  # naming the pinned folders reads the name files there

    app = FastAPI()
    app.state.config = config
    app.state.telemetry_writer = writer
    pipeline = MagicMock()
    pipeline.global_embedder = embedder
    pipeline.get_all_collections_meta = AsyncMock(
        side_effect=lambda namespace: [m for m in all_meta or [] if m.namespace == namespace]
    )
    app.state.pipeline = pipeline

    app.add_middleware(RequestContextMiddleware, header_name="X-Request-ID")

    @app.middleware("http")
    async def _inject_namespace(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.namespace = DEFAULT_NAMESPACE
        return await call_next(request)

    app.include_router(router)
    return app


def _writer() -> MagicMock:
    return MagicMock(spec=TelemetryWriter)


def _entry(writer: MagicMock) -> TelemetryEntry:
    writer.enqueue.assert_called_once()
    entry = writer.enqueue.call_args[0][0]
    assert isinstance(entry, TelemetryEntry)
    return entry


def _post(app: FastAPI, body: dict[str, Any], *, raise_server_exceptions: bool = True) -> Any:
    with TestClient(app, raise_server_exceptions=raise_server_exceptions) as client:
        return client.post("/route", json=body)


# ---------------------------------------------------------------------------
# S7, S8: 400 bodies and the validation order
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("query", ["", "   ", "\t\n"])
def test_route_400_bodies_and_validation_order(query: str) -> None:
    """A blank query is rejected first, even together with slots below 1; slots alone has its own text."""
    app = _make_app()
    with patch(_BUILD_ROUTER) as build:
        blank = _post(app, {"query": query})
        blank_and_bad_slots = _post(app, {"query": query, "slots": 0})
        bad_slots = _post(app, {"query": "hello", "slots": 0})
        negative_slots = _post(app, {"query": "hello", "slots": -3})

    assert blank.status_code == 400
    assert blank.json() == {"detail": "query must not be empty"}
    assert blank_and_bad_slots.status_code == 400
    assert blank_and_bad_slots.json() == {"detail": "query must not be empty"}
    assert bad_slots.status_code == 400
    assert bad_slots.json() == {"detail": "slots must be >= 1"}
    assert negative_slots.status_code == 400
    assert negative_slots.json() == {"detail": "slots must be >= 1"}
    build.assert_not_called()


# ---------------------------------------------------------------------------
# S16: the 504 body
# ---------------------------------------------------------------------------


def test_route_504_body_is_exactly_routing_timed_out() -> None:
    app = _make_app()
    with patch(_BUILD_ROUTER, return_value=_FakeColRouter(raise_on_get=TimeoutError())):
        resp = _post(app, {"query": "slow"})

    assert resp.status_code == 504
    assert resp.json() == {"detail": "routing timed out"}


def test_route_a_store_timeout_during_the_listing_is_also_a_504() -> None:
    """Any ``TimeoutError`` inside the handler (here the collection listing) answers the same 504."""
    app = _make_app()
    app.state.pipeline.get_all_collections_meta = AsyncMock(side_effect=TimeoutError())
    resp = _post(app, {"query": "slow"})

    assert resp.status_code == 504
    assert resp.json() == {"detail": "routing timed out"}


# ---------------------------------------------------------------------------
# S18: the plain-text 500
# ---------------------------------------------------------------------------


def test_route_plain_text_500_status_content_type_length_and_body() -> None:
    app = _make_app()
    with patch(_BUILD_ROUTER, return_value=_FakeColRouter(raise_on_get=RuntimeError("boom"))):
        resp = _post(app, {"query": "hello"}, raise_server_exceptions=False)

    assert resp.status_code == 500
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert resp.headers["content-length"] == _PLAIN_500_CONTENT_LENGTH == "21"
    assert resp.text == _PLAIN_500_BODY


@pytest.mark.parametrize("failing_step", ["listing", "router_build"])
def test_route_listing_and_router_build_failures_are_the_same_plain_text_500(failing_step: str) -> None:
    app = _make_app()
    if failing_step == "listing":
        app.state.pipeline.get_all_collections_meta = AsyncMock(side_effect=RuntimeError("store down"))
        resp = _post(app, {"query": "hello"}, raise_server_exceptions=False)
    else:
        with patch(_BUILD_ROUTER, side_effect=RuntimeError("no embedder")):
            resp = _post(app, {"query": "hello"}, raise_server_exceptions=False)

    assert resp.status_code == 500
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert resp.text == _PLAIN_500_BODY


# ---------------------------------------------------------------------------
# S13, S14, S24: the success shape, the unstripped query, FastAPI's 422 and the 401
# ---------------------------------------------------------------------------


def test_route_response_has_exactly_four_keys_and_the_router_gets_the_query_unstripped(tmp_path: Path) -> None:
    fake = _FakeColRouter(pre_context="block", routable=["col_b", "col_c"], decomposer=True)
    app = _make_app(all_meta=[CollectionMeta(name="col_a", namespace=DEFAULT_NAMESPACE)], pinned=["/data/col_a"], db_path=tmp_path)
    query = "  a padded query \n"
    with patch(_BUILD_ROUTER, return_value=fake):
        resp = _post(app, {"query": query})

    assert resp.status_code == 200
    assert resp.json() == {
        "pre_context": "block",
        "pinned_names": ["col_a"],
        "routable_names": ["col_b", "col_c"],
        "decomposer_invoked": True,
    }
    assert set(resp.json()) == _ROUTE_FIELDS
    assert fake.get_pre_context_calls[0]["query"] == query


def test_route_null_pre_context_stays_null_in_the_four_keys() -> None:
    app = _make_app()
    with patch(_BUILD_ROUTER, return_value=_FakeColRouter(pre_context=None)):
        resp = _post(app, {"query": "hello"})

    assert resp.status_code == 200
    assert resp.json() == {
        "pre_context": None,
        "pinned_names": [],
        "routable_names": [],
        "decomposer_invoked": False,
    }


@pytest.mark.parametrize("body", [{}, {"slots": 2}, {"query": None}, {"query": 123}, {"query": ["x"]}])
def test_route_a_missing_or_non_string_query_answers_fastapis_422_and_records_nothing(body: dict[str, Any]) -> None:
    writer = _writer()
    app = _make_app(writer=writer)
    with patch(_BUILD_ROUTER) as build:
        resp = _post(app, body)

    assert resp.status_code == 422
    assert isinstance(resp.json()["detail"], list)
    build.assert_not_called()
    writer.enqueue.assert_not_called()


def test_route_an_unauthenticated_call_answers_401_and_records_nothing(tmp_path: Path) -> None:
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, JobStore(path=tmp_path / "jobs.json"), config_path=tmp_path / "config.toml")
    writer = _writer()
    app.state.telemetry_writer = writer

    with patch(_BUILD_ROUTER) as build:
        resp = TestClient(app).post("/route", json={"query": "hello"})
        wrong_key = TestClient(app, headers={"Authorization": "Bearer not-the-key"}).post(
            "/route", json={"query": "hello"}
        )

    assert resp.status_code == 401
    assert wrong_key.status_code == 401
    build.assert_not_called()
    writer.enqueue.assert_not_called()


# ---------------------------------------------------------------------------
# S23 (and S9, S10): one router per call, seeded with the namespace's collections
# ---------------------------------------------------------------------------


def test_route_builds_one_router_seeded_with_the_namespace_meta_and_keeps_pinned_config_order(tmp_path: Path) -> None:
    meta = [
        CollectionMeta(name="alpha", namespace=DEFAULT_NAMESPACE),
        CollectionMeta(name="zeta", namespace=DEFAULT_NAMESPACE),
        CollectionMeta(name="other", namespace="someone-else"),
        CollectionMeta(name="gamma", namespace=DEFAULT_NAMESPACE),
    ]
    embedder = object()
    app = _make_app(
        all_meta=meta,
        # zeta before alpha: config order, not name order; "other" belongs to another namespace;
        # "missing" is not in any namespace.
        pinned=["/data/zeta", "/data/other", "/data/alpha", "/data/missing"],
        embedder=embedder,
        db_path=tmp_path,
    )
    app.state.config.routing_shortlist_size = 6
    fake = _FakeColRouter(pre_context=None, routable=["gamma"])
    with patch(_BUILD_ROUTER, return_value=fake) as build:
        resp = _post(app, {"query": "hello"})
        resp_slots = _post(app, {"query": "hello", "slots": 2})

    assert resp.json()["pinned_names"] == ["zeta", "alpha"]
    assert build.call_count == 2  # one router per call
    first, second = build.call_args_list
    assert first.args[0] is app.state.config
    assert first.args[1] == 6  # routing_shortlist_size when slots is omitted
    assert second.args[1] == 2  # slots when given
    for call in (first, second):
        assert call.kwargs["embedder"] is embedder
        seeded = call.kwargs["initial_metadata"]
        assert [m.name for m in seeded] == ["alpha", "zeta", "gamma"]  # this namespace only, store order
    assert fake.get_pre_context_calls[0] == {
        "query": "hello",
        "pinned_names": ["zeta", "alpha"],
        "available_slots": 6,
    }
    assert resp_slots.status_code == 200
    assert fake.get_pre_context_calls[1]["available_slots"] == 2


def test_route_an_empty_namespace_seeds_an_empty_list_and_makes_no_self_http_fetch() -> None:
    """The real router, seeded with ``[]``, answers empty and null without the self-HTTP metadata fetch."""
    app = _make_app(all_meta=[CollectionMeta(name="foreign", namespace="someone-else")], embedder=MagicMock())

    with patch("archon_search.router.httpx.AsyncClient", side_effect=AssertionError("self-HTTP fetch")) as http:
        resp = _post(app, {"query": "hello"})

    assert resp.status_code == 200
    assert resp.json() == {
        "pre_context": None,
        "pinned_names": [],
        "routable_names": [],
        "decomposer_invoked": False,
    }
    http.assert_not_called()


def test_route_passes_the_seeded_empty_list_not_none_to_the_router() -> None:
    app = _make_app(all_meta=[])
    with patch(_BUILD_ROUTER, return_value=_FakeColRouter(pre_context=None)) as build:
        _post(app, {"query": "hello"})

    assert build.call_args.kwargs["initial_metadata"] == []


# ---------------------------------------------------------------------------
# S21: the stage-timings record on an internal error
# ---------------------------------------------------------------------------


def test_route_internal_error_logs_a_stage_timings_record_with_a_null_collection_and_a_total_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _make_app(stage_timings=True)
    with (
        patch(_BUILD_ROUTER, return_value=_FakeColRouter(raise_on_get=RuntimeError("boom"))),
        caplog.at_level(logging.INFO, logger="archon_search"),
    ):
        resp = _post(app, {"query": "hello"}, raise_server_exceptions=False)

    assert resp.status_code == 500
    records = [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"]
    assert len(records) == 1
    assert records[0].endpoint == "route"
    assert records[0].collection is None
    assert "total" in records[0].stage_timings_ms


def test_route_validation_error_logs_no_stage_timings_record(caplog: pytest.LogCaptureFixture) -> None:
    app = _make_app(stage_timings=True)
    with caplog.at_level(logging.INFO, logger="archon_search"):
        resp = _post(app, {"query": " "})

    assert resp.status_code == 400
    assert [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"] == []


# ---------------------------------------------------------------------------
# S18, S20: telemetry error kinds and the internal-error log line
# ---------------------------------------------------------------------------


def test_route_telemetry_error_kinds_and_the_internal_error_log_name_the_exception_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    empty_writer = _writer()
    _post(_make_app(writer=empty_writer), {"query": "  "})
    empty = _entry(empty_writer)
    assert (empty.endpoint, empty.status, empty.error_kind) == ("route", "validation_error", "empty_query")

    slots_writer = _writer()
    _post(_make_app(writer=slots_writer), {"query": "hello", "slots": 0})
    slots = _entry(slots_writer)
    assert (slots.endpoint, slots.status, slots.error_kind) == ("route", "validation_error", "slot_out_of_range")

    timeout_writer = _writer()
    with patch(_BUILD_ROUTER, return_value=_FakeColRouter(raise_on_get=TimeoutError())):
        _post(_make_app(writer=timeout_writer), {"query": "hello"})
    timed_out = _entry(timeout_writer)
    assert (timed_out.endpoint, timed_out.status, timed_out.error_kind) == ("route", "timeout", "timeout")

    failed_writer = _writer()
    with (
        patch(_BUILD_ROUTER, return_value=_FakeColRouter(raise_on_get=RuntimeError("secret-detail"))),
        caplog.at_level(logging.ERROR, logger="archon_search"),
    ):
        _post(_make_app(writer=failed_writer), {"query": "hello"}, raise_server_exceptions=False)
    failed = _entry(failed_writer)
    assert (failed.endpoint, failed.status) == ("route", "internal_error")
    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert "route handler failed: RuntimeError" in messages
    assert not any("secret-detail" in m for m in messages)  # the exception type, never its text
