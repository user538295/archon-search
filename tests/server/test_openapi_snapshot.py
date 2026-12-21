"""Snapshot test for the OpenAPI spec.

On first run (no baseline): fails with instructions to generate it.
With --update-openapi-snapshot flag: writes/overwrites the baseline and passes.
On subsequent runs: fails if the spec differs from the committed baseline.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from archon_search.config import SearchConfig
from archon_search.jobs.store import JobStore
from archon_search.key_manager import (
    BLANK_CURRENT_KEY_DETAIL,
    KEY_STORE_UNREADABLE_DETAIL,
    ROTATE_KEYS_JSON_FAILED_DETAIL,
    ROTATE_WRITE_FAILED_DETAIL,
)
from archon_search.server.app import create_app
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL
from archon_search.services.keys_service import (
    CREATE_KEY_FAILED_DETAIL,
    DEFAULT_KEY_REVOKE_REFUSED_DETAIL,
    DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL,
    ENV_KEY_ROTATE_CONFLICT_DETAIL,
    REVOKE_KEY_FAILED_DETAIL,
    ROTATE_KEY_FAILED_DETAIL,
)

SNAPSHOT_PATH = Path(__file__).parent / "openapi_snapshot.json"
# The contract suite keeps its own copy of the same document. Both are written from
# here so they cannot drift apart again (BE-18); their equality is pinned by
# ``tests/integration/test_be18_provider_notes_removal.py``.
CONTRACT_SNAPSHOT_PATH = Path(__file__).parents[1] / "contract" / "openapi_snapshot.json"
UPDATE_FLAG = "--update-openapi-snapshot"

# CPython 3.13 renamed the 422 reason phrase from "Unprocessable Entity" to
# "Unprocessable Content", and FastAPI derives auto-generated response descriptions
# from ``http.HTTPStatus``. The phrase is prose, not contract (the status code and the
# error schema are), so both spellings are folded onto one value — otherwise the
# snapshot could only ever match the interpreter it was generated on (CI pins 3.12,
# while ``requires-python`` allows 3.13+).
_CANONICAL_422_DESCRIPTION = "Unprocessable Entity"
_422_DESCRIPTION_ALIASES = frozenset({"Unprocessable Entity", "Unprocessable Content"})


def _strip_dynamic_fields(spec: dict) -> dict:  # type: ignore[type-arg]
    """Remove or canonicalise fields that change per build (dynamic CalVer version) or
    per interpreter (the HTTP 422 reason phrase) so the snapshot stays stable."""
    info = spec.get("info")
    if isinstance(info, dict):
        info.pop("version", None)
    for path_item in (spec.get("paths") or {}).values():
        # A path item also holds non-operation keys ("parameters", "summary"), hence the
        # isinstance guards rather than a bare .get() chain.
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            responses = operation.get("responses")
            response_422 = responses.get("422") if isinstance(responses, dict) else None
            if isinstance(response_422, dict) and response_422.get("description") in _422_DESCRIPTION_ALIASES:
                response_422["description"] = _CANONICAL_422_DESCRIPTION
    return spec


def test_openapi_spec_matches_snapshot(tmp_path: Path, pytestconfig: pytest.Config) -> None:
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    app = create_app(cfg, JobStore(path=tmp_path / "jobs.json"))
    spec = _strip_dynamic_fields(app.openapi())

    if pytestconfig.getoption(UPDATE_FLAG.lstrip("-").replace("-", "_"), default=False):
        serialised = json.dumps(spec, indent=2, sort_keys=True)
        SNAPSHOT_PATH.write_text(serialised)
        CONTRACT_SNAPSHOT_PATH.write_text(serialised)
        return

    if not SNAPSHOT_PATH.exists():
        pytest.fail(
            f"OpenAPI snapshot missing. Run with {UPDATE_FLAG} to generate:\n"
            f"  uv run pytest tests/server/test_openapi_snapshot.py {UPDATE_FLAG}"
        )

    baseline = _strip_dynamic_fields(json.loads(SNAPSHOT_PATH.read_text()))
    assert spec == baseline, (
        f"OpenAPI spec changed. If intentional, regenerate with:\n"
        f"  uv run pytest tests/server/test_openapi_snapshot.py {UPDATE_FLAG}"
    )


def test_openapi_snapshots_regenerated_match(tmp_path: Path) -> None:
    """What ``--update-openapi-snapshot`` writes is what both pinned files hold, and it carries the BE-26 fields
    (nullable, additive) on the list and detail shapes."""
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    spec = _strip_dynamic_fields(create_app(cfg, JobStore(path=tmp_path / "jobs.json")).openapi())

    for pinned in (SNAPSHOT_PATH, CONTRACT_SNAPSHOT_PATH):
        assert _strip_dynamic_fields(json.loads(pinned.read_text())) == spec, pinned

    schemas = spec["components"]["schemas"]
    for shape in ("CollectionSummary", "CollectionDetail"):
        properties = schemas[shape]["properties"]
        assert {"description_source", "description_status"} <= set(properties), shape
        for field in ("description_source", "description_status"):
            assert {"type": "null"} in properties[field]["anyOf"], f"{shape}.{field} must be nullable"


def test_openapi_describes_the_manual_description_routes(tmp_path: Path) -> None:
    """BE-31 (C6): ``PUT`` and ``DELETE /collections/{name}/description`` answer a ``CollectionDetail`` and document the
    404 and 503 of the namespace check and the busy lock; the PUT body is ``SetDescriptionBody``."""
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    spec = create_app(cfg, JobStore(path=tmp_path / "jobs.json")).openapi()

    operations = spec["paths"]["/collections/{name}/description"]
    assert set(operations) == {"put", "delete"}
    for verb in ("put", "delete"):
        responses = operations[verb]["responses"]
        assert responses["200"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/CollectionDetail"}
        assert {"401", "404", "503"} <= set(responses)
    assert operations["put"]["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/SetDescriptionBody"
    }
    assert operations["put"]["responses"]["422"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/HTTPValidationError"
    }
    assert spec["components"]["schemas"]["SetDescriptionBody"]["required"] == ["description"]


def test_openapi_search_request_top_k_is_an_integer_minimum_1_or_null_without_a_default(tmp_path: Path) -> None:
    """S39, C5: ``SearchRequest.top_k`` is optional and nullable (omitted means the configured ``top_k_return``)."""
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    spec = _strip_dynamic_fields(create_app(cfg, JobStore(path=tmp_path / "jobs.json")).openapi())

    for schema in (spec, json.loads(SNAPSHOT_PATH.read_text()), json.loads(CONTRACT_SNAPSHOT_PATH.read_text())):
        top_k = schema["components"]["schemas"]["SearchRequest"]["properties"]["top_k"]
        assert "default" not in top_k
        assert top_k["anyOf"] == [{"type": "integer", "minimum": 1}, {"type": "null"}]


def test_key_routes_declare_their_error_statuses_in_openapi(tmp_path: Path) -> None:
    """C5, S45: each key route declares exactly the error statuses of the C5 contract (plus the middleware's ``401``,
    which the C5 rendering omits and the routes declare): create ``403``/``422``/``500``, list ``403``/``422`` and no
    ``500`` (an unreadable ``keys.json`` lists as no keys, S13), revoke ``404``/``409``/``500``, rotate
    ``403``/``409``/``422``/``500``; the ``409`` of revoke carries both fixed default-key refusal texts."""
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    paths = create_app(cfg, JobStore(path=tmp_path / "jobs.json")).openapi()["paths"]

    error_detail = {"$ref": "#/components/schemas/ErrorDetail"}
    validation_error = {"$ref": "#/components/schemas/HTTPValidationError"}
    expected = {
        ("/keys", "post"): {"201", "401", "403", "422", "500"},
        ("/keys", "get"): {"200", "401", "403", "422"},
        ("/keys/{key_id}", "delete"): {"200", "401", "404", "409", "500"},
        ("/keys/rotate", "post"): {"200", "401", "403", "409", "422", "500"},
    }
    for (path, verb), statuses in expected.items():
        responses = paths[path][verb]["responses"]
        # ``DELETE`` declares no ``422`` (C5): the one in the document is FastAPI's own entry for a route with a path
        # parameter, never declared by the route, and it must stay the framework body.
        assert set(responses) - ({"422"} if verb == "delete" else set()) == statuses, (path, verb)
        if verb == "delete" and "422" in responses:
            assert responses["422"]["content"]["application/json"]["schema"] == validation_error
        for status in statuses - {"201", "200", "401", "422"}:
            assert responses[status]["content"]["application/json"]["schema"] == error_detail, (path, verb, status)
        if "422" in statuses:
            schema = responses["422"]["content"]["application/json"]["schema"]
            assert schema == {"anyOf": [error_detail, validation_error]}, (path, verb)

    revoke = paths["/keys/{key_id}"]["delete"]
    assert "403" not in revoke["responses"], "a revoke the caller may not make is one 404, so existence is not revealed"
    conflict = revoke["responses"]["409"]["description"]
    assert DEFAULT_KEY_REVOKE_REFUSED_DETAIL in conflict
    assert DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL in conflict
    assert "409" in revoke["description"]

    for path, verb, status, texts in (
        ("/keys", "post", "500", (KEY_STORE_UNREADABLE_DETAIL, CREATE_KEY_FAILED_DETAIL)),
        ("/keys/{key_id}", "delete", "500", (KEY_STORE_UNREADABLE_DETAIL, REVOKE_KEY_FAILED_DETAIL)),
        (
            "/keys/rotate",
            "post",
            "500",
            (
                KEY_STORE_UNREADABLE_DETAIL,
                ROTATE_WRITE_FAILED_DETAIL,
                ROTATE_KEYS_JSON_FAILED_DETAIL,
                BLANK_CURRENT_KEY_DETAIL,
                ROTATE_KEY_FAILED_DETAIL,
            ),
        ),
        ("/keys/rotate", "post", "409", (ENV_KEY_ROTATE_CONFLICT_DETAIL,)),
        ("/keys/rotate", "post", "403", (ADMIN_REQUIRED_DETAIL,)),
    ):
        description = paths[path][verb]["responses"][status]["description"]
        for text in texts:
            assert text in description, (path, verb, status, text)
