"""The REST key routes as thin adapters over ``KeysService``: create, list, revoke and rotate.

Each route resolves the caller, builds a command, awaits the service and renders the outcome or the ``ServiceError``
through one error table closed with ``assert_never`` over every ``ServiceErrorKind``.  The stub-service tests drive only
the adapter; the real-app test drives the whole stack over a real key store.  Every wire text below is a literal, so a
changed constant cannot change its own expectation.
"""
from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from archon_search.config import SearchConfig
from archon_search.jobs.scheduler import JobScheduler
from archon_search.jobs.store import JobStore
from archon_search.key_manager import ENV_VAR
from archon_search.server import routes_keys
from archon_search.server.app import create_app
from archon_search.services.keys_command import (
    KeysCreateCommand,
    KeysCreateOutcome,
    KeysListCommand,
    KeysListOutcome,
    KeysRevokeCommand,
    KeysRevokeOutcome,
    KeysRotateCommand,
    KeysRotateOutcome,
    KeyView,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

_NAMESPACE = "tenant-a"
_FACTORY = "archon_search.server.routes_keys.build_keys_service_from_state"
_KEY_ID = "key-1"
_DEFAULT_KEY_REFUSED = "the current default key cannot be revoked; run 'key rotate' to replace it"
_CREATE_FAILED = "key creation failed; see the server log for details"
_CREATED_AT = datetime(2030, 6, 7, 8, 9, 10, 123456, tzinfo=UTC)


def _key_view() -> KeyView:
    """One active managed key, the shape every render consumes."""
    return KeyView(
        id=_KEY_ID,
        namespace=_NAMESPACE,
        label="l",
        created_at=_CREATED_AT,
        expires_at=datetime(2031, 2, 3, 4, 5, 6, tzinfo=UTC),
        status="active",
        admin=False,
    )

# Kinds without a fixed detail take the caller's text; the others refuse one.
_DETAIL_FOR_KIND = {
    ServiceErrorKind.VALIDATION: "validation text",
    ServiceErrorKind.INVALID_GRAPH_MODE: "graph mode text",
    ServiceErrorKind.GRAPH_DISABLED: "graph disabled text",
    ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE: "scope filter text",
    ServiceErrorKind.INVALID_SCOPE_FILTER: "scope syntax text",
    ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT: "communities text",
    ServiceErrorKind.EXPLAIN_STAGE_FAILED: "stage error: RuntimeError",
    ServiceErrorKind.JOB_NOT_FAILED: "job is QUEUED; only a FAILED job can be resumed",
    ServiceErrorKind.JOB_NOT_CANCELLABLE: "a sync cannot be cancelled",
    ServiceErrorKind.KEY_FORBIDDEN: "admin key required",
    ServiceErrorKind.KEY_NOT_FOUND: "Key not found: 'key-1'",
    ServiceErrorKind.KEY_CONFLICT: _DEFAULT_KEY_REFUSED,
    ServiceErrorKind.KEY_OPERATION_FAILED: "key revocation failed; see the server log for details",
    ServiceErrorKind.COLLECTION_CONFLICT: "collection conflict text",
    ServiceErrorKind.COLLECTION_IN_USE: "collection in use text",
    ServiceErrorKind.PATH_UNSAFE: "path is unsafe text",
    ServiceErrorKind.INVALID_PARAMETER: "invalid parameter text",
    ServiceErrorKind.FILE_TOO_LARGE: "file too large text",
    ServiceErrorKind.PATH_NOT_FOUND: "path not found text",
}

# kind -> (status, JSON body).  The five key kinds are the rows the routes answer; ``VALIDATION`` is the ``422`` the
# create and list adapters answer; every other kind is an unreachable row (a JSON 500) that keeps the table exhaustive.
_ERROR_TABLE = [
    (ServiceErrorKind.KEY_FORBIDDEN, 403, {"detail": "admin key required"}),
    (ServiceErrorKind.KEY_NOT_FOUND, 404, {"detail": "Key not found: 'key-1'"}),
    (ServiceErrorKind.KEY_CONFLICT, 409, {"detail": _DEFAULT_KEY_REFUSED}),
    (
        ServiceErrorKind.KEY_STORE_UNREADABLE,
        500,
        {"detail": "keys.json could not be read; no key changes were made; see the server log for details"},
    ),
    (ServiceErrorKind.KEY_OPERATION_FAILED, 500, {"detail": "key revocation failed; see the server log for details"}),
    (ServiceErrorKind.VALIDATION, 422, {"detail": "validation text"}),
    (ServiceErrorKind.INVALID_GRAPH_MODE, 500, {"detail": "graph mode text"}),
    (ServiceErrorKind.GRAPH_DISABLED, 500, {"detail": "graph disabled text"}),
    (ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE, 500, {"detail": "scope filter text"}),
    (ServiceErrorKind.INVALID_SCOPE_FILTER, 500, {"detail": "scope syntax text"}),
    (ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT, 500, {"detail": "communities text"}),
    (ServiceErrorKind.NOT_FOUND, 500, {"detail": "collection not found"}),
    (ServiceErrorKind.METADATA_STORE_ERROR, 500, {"detail": "service unavailable: metadata store could not be reached"}),
    (ServiceErrorKind.EMBEDDER_NOT_READY, 500, {"detail": "service unavailable: embedding model still loading"}),
    (ServiceErrorKind.TIMEOUT, 500, {"detail": "search timed out"}),
    (ServiceErrorKind.HYDE_FAILED, 500, {"detail": "search failed"}),
    (ServiceErrorKind.INTERNAL, 500, {"detail": "search failed"}),
    (ServiceErrorKind.EXPLAIN_FAILED, 500, {"detail": "explain failed"}),
    (ServiceErrorKind.EXPLAIN_STAGE_FAILED, 500, {"detail": "stage error: RuntimeError"}),
    (ServiceErrorKind.EMBEDDER_LOAD_FAILED, 500, {"detail": "explain failed"}),
    (ServiceErrorKind.ROUTING_TIMED_OUT, 500, {"detail": "routing timed out"}),
    (ServiceErrorKind.ROUTE_FAILED, 500, {"detail": "route failed"}),
    (ServiceErrorKind.ROUTING_UNAVAILABLE, 500, {"detail": "service unavailable: routing could not be completed"}),
    (
        ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED,
        500,
        {"detail": "graph_mode is not supported with multi-collection fanout; use a single collection"},
    ),
    (ServiceErrorKind.NO_COLLECTIONS_AVAILABLE, 500, {"detail": "no collections available"}),
    (ServiceErrorKind.STORE_BUSY, 500, {"detail": "collection is busy with another write; retry later"}),
    (
        ServiceErrorKind.REINDEX_IN_PROGRESS,
        500,
        {"detail": "reindex in progress; wait for job to complete before changing embedding model"},
    ),
    (ServiceErrorKind.JOB_NOT_FOUND, 500, {"detail": "Job not found"}),
    (
        ServiceErrorKind.JOB_NOT_RESUMABLE,
        500,
        {"detail": "only export, import, and migration jobs support resume"},
    ),
    (ServiceErrorKind.JOB_NOT_FAILED, 500, {"detail": "job is QUEUED; only a FAILED job can be resumed"}),
    (ServiceErrorKind.JOB_SOURCE_NOT_FOUND, 500, {"detail": "source archive not found; cannot resume"}),
    (ServiceErrorKind.JOB_NOT_CANCELLABLE, 500, {"detail": "a sync cannot be cancelled"}),
    (ServiceErrorKind.JOB_STORE_WRITE_FAILED, 500, {"detail": "internal error"}),
    (ServiceErrorKind.ADMIN_REQUIRED, 500, {"detail": "this operation requires an admin API key"}),
    (ServiceErrorKind.COLLECTION_CONFLICT, 500, {"detail": "collection conflict text"}),
    (ServiceErrorKind.COLLECTION_IN_USE, 500, {"detail": "collection in use text"}),
    (
        ServiceErrorKind.CONFIG_PERSIST_FAILED,
        500,
        {"detail": "could not save the collection change to the config file; see the server log for details"},
    ),
    (
        ServiceErrorKind.COLLECTION_DROP_FAILED,
        500,
        {"detail": "could not remove the collection from the store; see the server log for details"},
    ),
    (ServiceErrorKind.INGEST_BUSY, 500, {"detail": "too many ingest jobs are running; retry later"}),
    (ServiceErrorKind.PATH_UNSAFE, 500, {"detail": "path is unsafe text"}),
    (ServiceErrorKind.ADD_FAILED, 500, {"detail": "internal error"}),
    (ServiceErrorKind.INVALID_PARAMETER, 500, {"detail": "invalid parameter text"}),
    (ServiceErrorKind.FILE_TOO_LARGE, 500, {"detail": "file too large text"}),
    (ServiceErrorKind.PATH_NOT_FOUND, 500, {"detail": "path not found text"}),
    (ServiceErrorKind.COLLECTION_UNAVAILABLE, 500, {"detail": "collection name is not available to this namespace"}),
]


def _app(*, authenticated: bool = True, admin: bool = False) -> FastAPI:
    app = FastAPI()
    app.include_router(routes_keys.router)
    app.state.key_store = MagicMock()
    if authenticated:

        @app.middleware("http")
        async def _stamp_identity(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.namespace = _NAMESPACE
            request.state.admin = admin
            return await call_next(request)

    return app


@pytest.fixture
def stub_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.revoke = AsyncMock(return_value=KeysRevokeOutcome(id=_KEY_ID))
    with patch(_FACTORY, return_value=service):
        yield service


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


def test_keys_rest_error_table_covers_every_kind() -> None:
    assert {row[0] for row in _ERROR_TABLE} == set(ServiceErrorKind)
    assert len(_ERROR_TABLE) == len(set(ServiceErrorKind))


@pytest.mark.parametrize(("kind", "status", "body"), _ERROR_TABLE, ids=[row[0].value for row in _ERROR_TABLE])
def test_revoke_error_rows_per_kind_and_the_exhaustive_table(
    stub_service: MagicMock, kind: ServiceErrorKind, status: int, body: dict
) -> None:
    """S51: the five key kinds answer ``403``, ``404``, ``409``, ``500``, ``500``; ``VALIDATION`` is the ``422``."""
    stub_service.revoke = AsyncMock(side_effect=ServiceError(kind, _DETAIL_FOR_KIND.get(kind)))

    response = _client(_app()).delete(f"/keys/{_KEY_ID}")

    assert (response.status_code, response.json()) == (status, body)


def test_revoke_success_renders_the_outcome_and_hands_the_service_the_caller_and_the_command(
    stub_service: MagicMock,
) -> None:
    response = _client(_app()).delete(f"/keys/{_KEY_ID}")

    assert (response.status_code, response.json()) == (200, {"id": _KEY_ID, "status": "revoked"})
    command, caller = stub_service.revoke.await_args.args
    assert command == KeysRevokeCommand(key_id=_KEY_ID)
    assert (caller.namespace, caller.admin) == (_NAMESPACE, False)


def test_revoke_without_an_authenticated_caller_is_401_and_builds_no_service() -> None:
    with patch(_FACTORY) as factory:
        response = _client(_app(authenticated=False)).delete(f"/keys/{_KEY_ID}")

    assert (response.status_code, response.json()) == (401, {"detail": "authentication required"})
    factory.assert_not_called()


# --- real app, real store -------------------------------------------------------------------------------------------


def _fresh_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, env_key: str | None = None) -> FastAPI:
    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(tmp_path))
    if env_key is None:
        monkeypatch.delenv(ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(ENV_VAR, env_key)
    config = SearchConfig()
    config.db_path = str(tmp_path / "db")
    store = JobStore(path=tmp_path / "jobs.json")
    scheduler = JobScheduler(store=store, max_concurrent=config.jobs.max_concurrent_bulk, dispatch_fn=lambda job: None)
    return create_app(config, store, scheduler=scheduler)


@pytest.mark.integration
def test_delete_of_the_current_default_keys_record_answers_409_with_the_fixed_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S19 REST leg: a rotation gives the default key a record; revoking it is refused and the key keeps working."""
    app = _fresh_app(tmp_path, monkeypatch)
    first_token = app.state.api_key
    with TestClient(app) as client:
        rotated = client.post("/keys/rotate", json={}, headers={"Authorization": f"Bearer {first_token}"})
        assert rotated.status_code == 200, rotated.text
        default_key = rotated.json()
        bearer = {"Authorization": f"Bearer {default_key['token']}"}

        refused = client.delete(f"/keys/{default_key['new_key_id']}", headers=bearer)

        assert (refused.status_code, refused.json()) == (409, {"detail": _DEFAULT_KEY_REFUSED})
        listing = client.get("/keys", headers=bearer)
        assert listing.status_code == 200
        assert [r["status"] for r in listing.json()["keys"] if r["id"] == default_key["new_key_id"]] == ["active"]

        ordinary = client.post("/keys", json={"namespace": "default"}, headers=bearer).json()
        revoked = client.delete(f"/keys/{ordinary['id']}", headers=bearer)
        assert (revoked.status_code, revoked.json()) == (200, {"id": ordinary["id"], "status": "revoked"})


# --- create and list adapters ---------------------------------------------------------------------------------------


def test_create_key_hands_the_command_and_caller_over_and_renders_the_outcome(stub_service: MagicMock) -> None:
    """S45: the adapter builds the command, passes the caller and renders the created key (token included)."""
    key = _key_view()
    stub_service.create = AsyncMock(return_value=KeysCreateOutcome(key=key, token="raw-token"))

    response = _client(_app()).post(
        "/keys", json={"namespace": _NAMESPACE, "label": "l", "expires_at": "2031-02-03T04:05:06Z"}
    )

    assert response.status_code == 201, response.text
    assert response.json() == {
        "id": key.id,
        "token": "raw-token",
        "namespace": _NAMESPACE,
        "label": "l",
        "created_at": "2030-06-07T08:09:10.123456Z",
        "expires_at": "2031-02-03T04:05:06Z",
        "status": "active",
        "admin": False,
    }
    command, caller = stub_service.create.await_args.args
    # The REST request model already parsed the aware datetime: the command carries it, not the string.
    assert command == KeysCreateCommand(
        namespace=_NAMESPACE, label="l", expires_at=datetime(2031, 2, 3, 4, 5, 6, tzinfo=UTC), admin=False
    )
    assert (caller.namespace, caller.admin) == (_NAMESPACE, False)


def test_list_keys_hands_the_command_and_caller_over_and_renders_the_hidden_count(stub_service: MagicMock) -> None:
    """S45: the list adapter passes its query parameters and renders the list without a token."""
    stub_service.list = AsyncMock(return_value=KeysListOutcome(keys=(_key_view(),), hidden_revoked_count=2))

    response = _client(_app()).get("/keys?status=all&namespace=tenant-a")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["hidden_revoked_count"] == 2
    assert [row["id"] for row in body["keys"]] == ["key-1"]
    assert "token" not in body["keys"][0]
    command, caller = stub_service.list.await_args.args
    assert command == KeysListCommand(status="all", namespace=_NAMESPACE)
    assert caller.namespace == _NAMESPACE


def test_create_key_unexpected_failure_answers_the_fixed_500_text(stub_service: MagicMock) -> None:
    """S53 REST create leg: the fixed text, never the store's message."""
    stub_service.create = AsyncMock(
        side_effect=ServiceError(ServiceErrorKind.KEY_OPERATION_FAILED, _CREATE_FAILED)
    )

    response = _client(_app()).post("/keys", json={"namespace": _NAMESPACE})

    assert (response.status_code, response.json()) == (500, {"detail": _CREATE_FAILED})


def test_naive_expires_at_and_an_unknown_status_are_the_framework_422() -> None:
    """C5: the request models reject a naive ``expires_at`` and a status outside the closed set before the adapter."""
    client = _client(_app())

    naive = client.post("/keys", json={"namespace": _NAMESPACE, "expires_at": "2030-01-01T00:00:00"})
    status = client.get("/keys?status=bogus")

    assert naive.status_code == 422
    assert "expires_at" in naive.text
    assert status.status_code == 422
    assert "status" in status.text


def test_rotate_rejects_non_admin_before_field_validation_but_after_json_parsing() -> None:
    with patch(_FACTORY) as factory, _client(_app()) as client:
        invalid_field = client.post("/keys/rotate", json={"grace_seconds": -1})
        malformed_json = client.post("/keys/rotate", content="{", headers={"Content-Type": "application/json"})

    assert (invalid_field.status_code, invalid_field.json()) == (403, {"detail": "this operation requires an admin API key"})
    assert malformed_json.status_code == 422
    assert malformed_json.json()["detail"][0]["type"] == "json_invalid"
    factory.assert_not_called()


@pytest.mark.parametrize("grace_seconds", [None, 42])
def test_rotate_passes_grace_and_admin_identity_and_returns_the_rotated_key(
    stub_service: MagicMock, grace_seconds: int | None
) -> None:
    stub_service.rotate = AsyncMock(return_value=KeysRotateOutcome("new-id", "new-token", None, None, None))
    body = {} if grace_seconds is None else {"grace_seconds": grace_seconds}
    with _client(_app(admin=True)) as client:
        response = client.post("/keys/rotate", json=body)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "new_key_id": "new-id",
        "token": "new-token",
        "status": "active",
        "old_key_id": None,
        "old_key_expires_at": None,
        "old_key_status": None,
    }
    command, caller = stub_service.rotate.await_args.args
    assert command == KeysRotateCommand(grace_seconds=grace_seconds)
    assert (caller.namespace, caller.admin) == (_NAMESPACE, True)


@pytest.mark.parametrize(
    ("kind", "status", "detail"),
    [
        (
            ServiceErrorKind.KEY_CONFLICT, 409,
            (
                "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
                "unset it first and restart the server to use managed key rotation."
            ),
        ),
        (
            ServiceErrorKind.KEY_OPERATION_FAILED, 500,
            "the server's current default key is blank; see the server log for details",
        ),
        (
            ServiceErrorKind.KEY_OPERATION_FAILED, 500,
            "Failed to write .search.env — rotation aborted; keys.json unchanged.",
        ),
        (
            ServiceErrorKind.KEY_OPERATION_FAILED, 500,
            (
                "Rotation incomplete: .search.env holds the new key but keys.json was not updated; "
                "see the server log for details"
            ),
        ),
        (ServiceErrorKind.KEY_OPERATION_FAILED, 500, "key rotation failed; see the server log for details"),
        (
            ServiceErrorKind.KEY_STORE_UNREADABLE, 500,
            "keys.json could not be read; no key changes were made; see the server log for details",
        ),
    ],
    ids=["env-conflict", "blank-current-key", "key-file-write", "incomplete", "unexpected", "unreadable-store"],
)
def test_rotate_reports_the_service_error_with_its_fixed_detail(
    stub_service: MagicMock, kind: ServiceErrorKind, status: int, detail: str
) -> None:
    error = ServiceError(kind, None if kind == ServiceErrorKind.KEY_STORE_UNREADABLE else detail)
    stub_service.rotate = AsyncMock(side_effect=error)
    with _client(_app(admin=True)) as client:
        response = client.post("/keys/rotate", json={})

    stub_service.rotate.assert_awaited_once()
    assert response.status_code == status, response.text
    assert response.json() == {"detail": detail}
