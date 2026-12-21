"""Key management REST endpoints — POST /keys, GET /keys, DELETE /keys/{id}, POST /keys/rotate (D7 BE-4, BE-6, BE-8)."""
from __future__ import annotations

import logging
import os
from typing import Any, Literal, assert_never

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.openapi.constants import REF_PREFIX
from fastapi.responses import JSONResponse

from archon_search.constants import _validate_namespace
from archon_search.key_manager import (
    BLANK_CURRENT_KEY_DETAIL,
    ENV_VAR,
    KEY_STORE_UNREADABLE_DETAIL,
    ROTATE_KEYS_JSON_FAILED_DETAIL,
    ROTATE_WRITE_FAILED_DETAIL,
    BlankCurrentKeyError,
    KeyFileWriteError,
    KeyRecord,
    KeyRotationInputError,
    KeyStore,
    KeyStoreUnreadableError,
    RotationIncompleteError,
    resolve_rotation_key_file,
    rotate_and_persist_default_key,
)
from archon_search.server.authz import (
    ADMIN_ONLY_RESPONSES,
    caller_identity,
    require_admin_dependency,
)
from archon_search.server.schemas import (
    ErrorDetail,
    KeyCreateRequest,
    KeyCreateResponse,
    KeyListResponse,
    KeyResponse,
    KeyRevokeResponse,
    KeyRotateRequest,
    KeyRotateResponse,
    render_key_revoke_outcome,
)
from archon_search.services.authz import (
    ADMIN_KEY_GRANT_DETAIL,
    FOREIGN_NAMESPACE_DETAIL,
    ForbiddenError,
    authorize_key_create,
    authorize_key_listing_namespace,
    can_manage_key,
)
from archon_search.services.container import build_keys_service_from_state
from archon_search.services.keys_command import (
    INVALID_NAMESPACE_DETAIL,
    KeysRevokeCommand,
)
from archon_search.services.keys_service import (
    CREATE_KEY_FAILED_DETAIL,
    DEFAULT_KEY_REVOKE_REFUSED_DETAIL,
    DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL,
    ENV_KEY_ROTATE_CONFLICT_DETAIL,
    REVOKE_KEY_FAILED_DETAIL,
    ROTATE_KEY_FAILED_DETAIL,
    TOML_KEY_HINT_DETAIL,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

logger = logging.getLogger(__name__)

router = APIRouter(tags=["keys"])

# The ``responses=`` mapping FastAPI takes: status code (or ``"default"``) to a response description.
_Responses = dict[int | str, dict[str, Any]]

# The ``401`` is answered by the API-key middleware before a handler runs; the C5 contract omits it, the routes declare it.
_ERROR_401: _Responses = {
    401: {"model": ErrorDetail},
}


def _error_422_response(description: str) -> _Responses:
    """The ``422`` of a key route: a framework body (``HTTPValidationError``) or a fixed ``{"detail": text}`` (C5).

    Declaring ``422`` replaces FastAPI's default request-validation entry, so both refs are written by hand
    (a single ``model`` would become a ``$ref`` sibling of the ``anyOf``).  Built fresh per route so no route can
    mutate a shared ``anyOf`` list.
    """
    return {
        422: {
            "description": description,
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": f"{REF_PREFIX}{ErrorDetail.__name__}"},
                            {"$ref": f"{REF_PREFIX}HTTPValidationError"},
                        ]
                    }
                }
            },
        },
    }


_FRAMEWORK_422 = (
    "Request validation failure (`HTTPValidationError`): input FastAPI rejects before the handler runs "
    "(%s); framework body, not a fixed text"
)

# A non-admin key manages only non-admin keys of its own namespace (see ``archon_search.services.authz``).
_ERROR_403_KEY_SCOPE: _Responses = {
    403: {"model": ErrorDetail, "description": FOREIGN_NAMESPACE_DETAIL},
}

_ERROR_403_KEY_CREATE: _Responses = {
    403: {
        "model": ErrorDetail,
        "description": (
            f'A non-admin caller asked for another namespace (body {{"detail": "{FOREIGN_NAMESPACE_DETAIL}"}}) '
            f'or for an admin key (body {{"detail": "{ADMIN_KEY_GRANT_DETAIL}"}})'
        ),
    },
}

_ERROR_500_CREATE: _Responses = {
    500: {
        "model": ErrorDetail,
        "description": (
            f'keys.json could not be read (body {{"detail": "{KEY_STORE_UNREADABLE_DETAIL}"}}) or the create failed '
            f'unexpectedly (body {{"detail": "{CREATE_KEY_FAILED_DETAIL}"}}); no key was issued'
        ),
    },
}

_ERROR_500_ROTATE: _Responses = {
    500: {
        "model": ErrorDetail,
        "description": (
            "The rotation failed or is incomplete; one fixed text per cause, the cause is only logged: "
            f'keys.json unreadable ("{KEY_STORE_UNREADABLE_DETAIL}"), the key file not written '
            f'("{ROTATE_WRITE_FAILED_DETAIL}"), keys.json not updated after the key file was written '
            f'("{ROTATE_KEYS_JSON_FAILED_DETAIL}"), a blank current default key ("{BLANK_CURRENT_KEY_DETAIL}") '
            f'or any other failure ("{ROTATE_KEY_FAILED_DETAIL}"); body {{"detail": text}}'
        ),
    },
}

_ERROR_409_ROTATE: _Responses = {
    409: {
        "model": ErrorDetail,
        "description": (
            f'ARCHON_SEARCH_API_KEY is set, so a rotation would change nothing (body {{"detail": "{ENV_KEY_ROTATE_CONFLICT_DETAIL}"}}); '
            "nothing is rotated"
        ),
    },
}

_ERROR_REVOKE: _Responses = {
    401: {"model": ErrorDetail},
    404: {
        "model": ErrorDetail,
        "description": (
            "An unknown id, a key the caller may not revoke (another namespace's key, or an admin key for a non-admin "
            f'caller; one answer, so existence is not revealed) or the literal id "null" (body {{"detail": "{TOML_KEY_HINT_DETAIL}"}})'
        ),
    },
    409: {
        "model": ErrorDetail,
        "description": (
            "The key is the server's current default key, which cannot be revoked "
            f'(body {{"detail": "{DEFAULT_KEY_REVOKE_REFUSED_DETAIL}"}}; '
            f'when ARCHON_SEARCH_API_KEY is set, body {{"detail": "{DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL}"}})'
        ),
    },
    500: {
        "model": ErrorDetail,
        "description": (
            f'keys.json could not be read (body {{"detail": "{KEY_STORE_UNREADABLE_DETAIL}"}}) or the revoke failed '
            f'unexpectedly (body {{"detail": "{REVOKE_KEY_FAILED_DETAIL}"}}); no key changes were made'
        ),
    },
}


def _error_response(error: ServiceError) -> JSONResponse:
    """The one error table of the key routes: a :class:`ServiceError` kind to its REST body and status.

    The key kinds map to ``403`` (``KEY_FORBIDDEN``), ``404`` (``KEY_NOT_FOUND``), ``409`` (``KEY_CONFLICT``) and ``500``
    (``KEY_STORE_UNREADABLE`` and ``KEY_OPERATION_FAILED``); every other kind is an unreachable ``500`` row that keeps the
    table exhaustive.  The body is always ``{"detail": error.detail}``, a fixed or typed text, never an exception's.
    """
    kind = error.kind
    match kind:
        case ServiceErrorKind.KEY_FORBIDDEN:
            return JSONResponse({"detail": error.detail}, status_code=403)
        case ServiceErrorKind.KEY_NOT_FOUND:
            return JSONResponse({"detail": error.detail}, status_code=404)
        case ServiceErrorKind.KEY_CONFLICT:
            return JSONResponse({"detail": error.detail}, status_code=409)
        case ServiceErrorKind.KEY_STORE_UNREADABLE | ServiceErrorKind.KEY_OPERATION_FAILED:
            return JSONResponse({"detail": error.detail}, status_code=500)
        case (
            ServiceErrorKind.VALIDATION
            | ServiceErrorKind.INVALID_GRAPH_MODE
            | ServiceErrorKind.GRAPH_DISABLED
            | ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE
            | ServiceErrorKind.INVALID_SCOPE_FILTER
            | ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT
            | ServiceErrorKind.NOT_FOUND
            | ServiceErrorKind.METADATA_STORE_ERROR
            | ServiceErrorKind.EMBEDDER_NOT_READY
            | ServiceErrorKind.TIMEOUT
            | ServiceErrorKind.HYDE_FAILED
            | ServiceErrorKind.INTERNAL
            | ServiceErrorKind.EXPLAIN_FAILED
            | ServiceErrorKind.EXPLAIN_STAGE_FAILED
            | ServiceErrorKind.EMBEDDER_LOAD_FAILED
            | ServiceErrorKind.ROUTING_UNAVAILABLE
            | ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
            | ServiceErrorKind.NO_COLLECTIONS_AVAILABLE
            | ServiceErrorKind.ROUTING_TIMED_OUT
            | ServiceErrorKind.ROUTE_FAILED
            | ServiceErrorKind.JOB_NOT_FOUND
            | ServiceErrorKind.JOB_NOT_RESUMABLE
            | ServiceErrorKind.JOB_NOT_FAILED
            | ServiceErrorKind.JOB_SOURCE_NOT_FOUND
            | ServiceErrorKind.JOB_NOT_CANCELLABLE
            | ServiceErrorKind.JOB_STORE_WRITE_FAILED
        ):
            # The key routes never raise these (only another endpoint does); the row keeps the table exhaustive.
            return JSONResponse({"detail": error.detail}, status_code=500)
    assert_never(kind)


def _key_record_to_response(record: KeyRecord) -> KeyResponse:
    """Convert a ``KeyRecord`` to its REST response representation."""
    return KeyResponse(
        id=record.id,
        namespace=record.namespace,
        label=record.label,
        created_at=record.created_at,
        expires_at=record.expires_at,
        status=record.status,
        admin=record.admin,
    )


@router.post(
    "/keys",
    status_code=201,
    response_model=KeyCreateResponse,
    responses={
        **_ERROR_401,
        **_ERROR_403_KEY_CREATE,
        **_error_422_response(
            f'An invalid namespace (body {{"detail": "{INVALID_NAMESPACE_DETAIL}"}}, without the name); or '
            + _FRAMEWORK_422 % "a naive or invalid expires_at, a malformed body"
        ),
        **_ERROR_500_CREATE,
    },
)
async def create_key(body: KeyCreateRequest, request: Request) -> KeyCreateResponse:
    """Issue a new managed API key.

    The raw bearer token is returned exactly once in the response ``token``
    field. It is never stored on disk — only its SHA-256 hash is persisted.

    Returns 403 for a non-admin caller that asks for another namespace or an admin key, 422 for an invalid
    namespace, and 500 with a fixed text when ``keys.json`` cannot be read or the create fails unexpectedly.
    """
    try:
        authorize_key_create(caller_identity(request), namespace=body.namespace, admin=body.admin)
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # Validate namespace before any side-effects.
    try:
        _validate_namespace(body.namespace)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    key_store: KeyStore = request.app.state.key_store
    try:
        created = await key_store.create(
            ns=body.namespace,
            label=body.label,
            expires_at=body.expires_at,
            admin=body.admin,
        )
    except KeyStoreUnreadableError:
        raise HTTPException(status_code=500, detail=KEY_STORE_UNREADABLE_DETAIL)

    return KeyCreateResponse(
        id=created.id,
        token=created.token,
        namespace=body.namespace,
        label=body.label,
        # Use the exact created_at from the store record to prevent divergence
        # between the POST response and future GET /keys (which reads from disk).
        created_at=created.created_at,
        expires_at=body.expires_at,
        status="active",
        admin=body.admin,
    )


@router.get(
    "/keys",
    response_model=KeyListResponse,
    responses={
        **_ERROR_401,
        **_ERROR_403_KEY_SCOPE,
        **_error_422_response(_FRAMEWORK_422 % "a status other than active, revoked or all"),
    },
)
async def list_keys(
    request: Request,
    status: Literal["active", "revoked", "all"] = Query(default="active"),
    namespace: str | None = Query(default=None),
) -> KeyListResponse:
    """List API keys.

    By default (``status=active``) only active keys are returned; revoked keys
    are counted in ``hidden_revoked_count`` as a hint to the operator.

    TOML synthetic keys (``id=null``) are always included in the active view
    because they are always active — they can only be removed by editing
    ``archon-search.toml`` and restarting the server.

    Query parameters:

    - ``status`` — ``active`` (default), ``revoked``, or ``all``.
    - ``namespace`` — optional namespace scope applied before status filtering;
      ``hidden_revoked_count`` reflects only revoked keys within this namespace.

    Returns 403 when a non-admin caller asks for another namespace.  An unreadable ``keys.json`` lists as
    no keys rather than failing, so this route declares no 500.
    """
    identity = caller_identity(request)
    try:
        namespace = authorize_key_listing_namespace(identity, namespace)
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    key_store: KeyStore = request.app.state.key_store
    all_records = [r for r in await key_store.list_keys() if can_manage_key(identity, r)]

    # Apply optional namespace filter first so that hidden_revoked_count
    # reflects only keys hidden from THIS scoped view (not global counts).
    if namespace is not None:
        scope = [r for r in all_records if r.namespace == namespace]
    else:
        scope = all_records

    # Apply status filter within the scoped set.
    if status == "active":
        filtered = [r for r in scope if r.status == "active"]
        hidden_revoked_count = sum(1 for r in scope if r.status == "revoked")
    elif status == "revoked":
        filtered = [r for r in scope if r.status == "revoked"]
        hidden_revoked_count = 0
    else:  # "all"
        filtered = list(scope)
        hidden_revoked_count = 0

    return KeyListResponse(
        keys=[_key_record_to_response(r) for r in filtered],
        hidden_revoked_count=hidden_revoked_count,
    )


@router.delete(
    "/keys/{key_id}",
    response_model=KeyRevokeResponse,
    responses=_ERROR_REVOKE,
)
async def revoke_key(key_id: str, request: Request) -> KeyRevokeResponse | JSONResponse:
    """Revoke a managed API key.

    Idempotent: calling this on an already-revoked key returns 200 (desired
    state already achieved).

    Returns 404 for unknown IDs.  TOML synthetic keys (``id=null``) cannot be
    targeted by this endpoint — the literal string ``"null"`` returns 404 with
    a hint to edit ``archon-search.toml`` instead.

    Returns 409 for the record of the server's current default key: revoking it
    would lock every client out, so run ``key rotate`` to replace it first (when
    ``ARCHON_SEARCH_API_KEY`` is set the text says to unset it and restart the
    server before rotating).

    Returns 500 with a fixed text when ``keys.json`` cannot be read or the
    revoke fails unexpectedly; the cause is only logged.
    """
    caller = caller_identity(request)
    service = build_keys_service_from_state(request.app.state)
    try:
        outcome = await service.revoke(KeysRevokeCommand(key_id=key_id), caller)
    except ServiceError as error:
        return _error_response(error)
    return render_key_revoke_outcome(outcome)


@router.post(
    "/keys/rotate",
    response_model=KeyRotateResponse,
    responses={
        **_ERROR_401,
        **ADMIN_ONLY_RESPONSES,
        **_ERROR_409_ROTATE,
        **_error_422_response(_FRAMEWORK_422 % "a malformed body or a grace_seconds outside its bounds"),
        **_ERROR_500_ROTATE,
    },
    dependencies=[Depends(require_admin_dependency)],
)
async def rotate_key(body: KeyRotateRequest, request: Request) -> KeyRotateResponse:
    """Rotate the default API key (admin key required: it replaces the server-wide default key).

    Generates a new managed API key, writes the new raw token to ``.search.env``,
    and revokes (or grace-expires) the old default key in ``keys.json``.

    Returns 409 when ``ARCHON_SEARCH_API_KEY`` env var is set — the env var
    always overrides ``.search.env`` in the running process, so rotation would
    be a silent no-op from the operator's perspective (S23).

    The ``grace_seconds`` request body field overrides the TOML
    ``[auth].rotate_grace_seconds`` config default.  When absent, the config
    default is used.  When both are 0, the old key is immediately revoked.

    Returns 403 for a non-admin caller (before the body is validated) and 500 with a fixed text per cause when the
    rotation fails; the cause is only logged.
    """
    if os.environ.get(ENV_VAR):
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
                "unset it first and restart the server to use managed key rotation."
            ),
        )

    key_store: KeyStore = request.app.state.key_store
    config = request.app.state.config

    # Determine grace_seconds: body wins over config default.
    grace_seconds: int
    if body.grace_seconds is not None:
        grace_seconds = body.grace_seconds
    else:
        grace_seconds = config.auth.rotate_grace_seconds

    async def read_current_token() -> str:
        # app.state.api_key is the token the dynamic middleware path accepts as the default key.
        return request.app.state.api_key

    def publish_new_token(new_token: str) -> None:
        # Runs inside the rotation lock, so the next rotation reads this token.
        request.app.state.api_key = new_token

    # The body's grace_seconds is already bounded by KeyRotateRequest (standard 422), so a
    # rejected input here comes from server state (a blank app.state.api_key, or an
    # unvalidated config grace): a server fault, answered 500 with its curated text.
    # If keys.json fails after .search.env was written, app.state.api_key is NOT updated, so
    # the old key stays current: recover by rotating again (REST or MCP) authenticated with
    # the old key, BEFORE any restart — a restart would make the orphaned .search.env token
    # the default key.
    try:
        result = await rotate_and_persist_default_key(
            key_store,
            key_file=resolve_rotation_key_file(),
            read_current_token=read_current_token,
            grace_seconds=grace_seconds,
            publish_new_token=publish_new_token,
        )
    except (BlankCurrentKeyError, KeyRotationInputError) as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except KeyStoreUnreadableError:
        raise HTTPException(status_code=500, detail=KEY_STORE_UNREADABLE_DETAIL)
    except KeyFileWriteError:
        raise HTTPException(status_code=500, detail=ROTATE_WRITE_FAILED_DETAIL)
    except RotationIncompleteError:
        raise HTTPException(status_code=500, detail=ROTATE_KEYS_JSON_FAILED_DETAIL)

    new_raw_token = result.new_token
    new_key_id = result.new_key_id
    old_record = result.old_record

    # Log rotation event for audit trail.
    old_key_id_str = old_record.id if old_record is not None else None
    logger.info(
        "rotate: new_key_id=%s old_key_id=%s grace_seconds=%d",
        new_key_id,
        old_key_id_str,
        grace_seconds,
    )

    # Build response.
    old_key_expires_at = None
    old_key_status = None
    if old_record is not None:
        old_key_expires_at = old_record.expires_at
        old_key_status = old_record.status

    return KeyRotateResponse(
        new_key_id=new_key_id,
        token=new_raw_token,
        status="active",
        old_key_id=old_key_id_str,
        old_key_expires_at=old_key_expires_at,
        old_key_status=old_key_status,
    )
