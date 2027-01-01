"""Field-level parity check (plan C9, brief Q3): the fields each interface carries, against an explicit mapping.

``field_parity.py`` holds the check (:func:`verify_request`, :func:`verify_response`) and the collectors that read the live
schemas; ``field_registry.py`` is the mapping, plain data like ``registry.py``. The contract is
``Documentation/Backlog/interface-parity/01_search-c9-field-parity.tsp`` (search) and ``tsp_contract/02_search_with_context-c10-field-parity.tsp``
(search with context: its own ``SWC_*`` tables over ``SEARCH_WITH_CONTEXT_SURFACES``) and ``tsp_contract/03_explain-c10-field-parity.tsp``
(explain: its own ``EXPLAIN_*`` tables over ``EXPLAIN_SURFACES``) and ``tsp_contract/04_route-c10-field-parity.tsp``
(route: its own ``ROUTE_*`` tables over ``ROUTE_SURFACES``) and ``tsp_contract/05_jobs_get_and_list-c9-field-parity.tsp`` (jobs: ``JOBS_*`` tables over one surface set per operation) and ``tsp_contract/06_job_resume_and_cancel-c9-field-parity.tsp`` (the resume and cancel operations: ``JOBS_RESUME_*`` and ``JOBS_CANCEL_*`` tables) and ``tsp_contract/07_keys-c9-field-parity.tsp`` (keys: ``KEYS_*`` tables over one surface set per operation: create, list, revoke, rotate). The unit tests here run against synthetic
mappings and field sets; the real mapping is checked against the live tree at the end. The surface-level registry check
(``test_parity.py``) is unchanged.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any, Literal

import pytest
from pydantic import BaseModel, Field

from archon_search.server import mcp as mcp_module
from tests.parity.field_parity import (
    COLLECTION_ADD_SURFACES,
    COLLECTION_DELETE_SURFACES,
    COLLECTION_DETAIL_SURFACES,
    COLLECTION_UPDATE_SURFACES,
    COLLECTIONS_LIST_SURFACES,
    DOCUMENTS_DELETE_SURFACES,
    DOCUMENTS_EXPIRING_SURFACES,
    DOCUMENTS_LIST_SURFACES,
    EXPLAIN_SURFACES,
    INGEST_SURFACES,
    JOBS_CANCEL_SURFACES,
    JOBS_GET_SURFACES,
    JOBS_LIST_SURFACES,
    JOBS_RESUME_SURFACES,
    KEYS_CREATE_SURFACES,
    KEYS_LIST_SURFACES,
    KEYS_REVOKE_SURFACES,
    KEYS_ROTATE_SURFACES,
    METADATA_REINDEX_SURFACES,
    REINDEX_SURFACES,
    ROUTE_SURFACES,
    SEARCH_SURFACES,
    SEARCH_WITH_CONTEXT_SURFACES,
    FieldParityFailure,
    FieldParityFinding,
    JobsFieldParitySurfaces,
    KeysFieldParitySurfaces,
    LiveFields,
    Surface,
    _cli_nested_command_fields,
    _rest_parameters,
    check_fixed_response_leaves,
    collect_collection_add_request_fields,
    collect_collection_add_response_fields,
    collect_collection_detail_response_fields,
    collect_collection_update_request_fields,
    collect_collection_update_response_fields,
    collect_collections_list_response_fields,
    collect_documents_request_fields,
    collect_documents_response_fields,
    collect_ingest_mcp_tool_fields,
    collect_ingest_request_fields,
    collect_ingest_response_fields,
    collect_jobs_request_fields,
    collect_jobs_response_fields,
    collect_keys_request_fields,
    collect_keys_response_fields,
    collect_reindex_request_fields,
    collect_reindex_response_fields,
    collect_request_fields,
    collect_response_fields,
    leaf_names,
    verify_request,
    verify_response,
)
from tests.parity.field_parity import (
    _openapi_parameters as field_parity_openapi_parameters,
)
from tests.parity.field_registry import (
    COLLECTION_ADD_REQUEST_FIELD_MAPPINGS,
    COLLECTION_ADD_RESPONSE_FIELD_MAPPINGS,
    COLLECTION_ADD_TRANSPORT_EXEMPTIONS,
    COLLECTION_DELETE_REQUEST_FIELD_MAPPINGS,
    COLLECTION_DELETE_RESPONSE_FIELD_MAPPINGS,
    COLLECTION_DELETE_TRANSPORT_EXEMPTIONS,
    COLLECTION_DETAIL_RESPONSE_FIELD_MAPPINGS,
    COLLECTION_UPDATE_REQUEST_FIELD_MAPPINGS,
    COLLECTION_UPDATE_TRANSPORT_EXEMPTIONS,
    COLLECTIONS_LIST_RESPONSE_FIELD_MAPPINGS,
    DOCUMENTS_DELETE_REQUEST_FIELD_MAPPINGS,
    DOCUMENTS_DELETE_RESPONSE_FIELD_MAPPINGS,
    DOCUMENTS_DELETE_TRANSPORT_EXEMPTIONS,
    DOCUMENTS_EXPIRING_REQUEST_FIELD_MAPPINGS,
    DOCUMENTS_EXPIRING_RESPONSE_FIELD_MAPPINGS,
    DOCUMENTS_EXPIRING_TRANSPORT_EXEMPTIONS,
    DOCUMENTS_LIST_REQUEST_FIELD_MAPPINGS,
    DOCUMENTS_LIST_RESPONSE_FIELD_MAPPINGS,
    DOCUMENTS_LIST_TRANSPORT_EXEMPTIONS,
    EXPLAIN_REQUEST_FIELD_MAPPINGS,
    EXPLAIN_RESPONSE_FIELD_MAPPINGS,
    INGEST_MCP_TOOL_OMISSIONS,
    INGEST_REQUEST_FIELD_MAPPINGS,
    INGEST_RESPONSE_FIELD_MAPPINGS,
    INGEST_TRANSPORT_EXEMPTIONS,
    JOBS_CANCEL_CLI_OPTION_EXEMPTION_REASONS,
    JOBS_CANCEL_REQUEST_FIELD_MAPPINGS,
    JOBS_CANCEL_RESPONSE_FIELD_MAPPINGS,
    JOBS_CANCEL_TRANSPORT_EXEMPTIONS,
    JOBS_GET_REQUEST_FIELD_MAPPINGS,
    JOBS_GET_RESPONSE_FIELD_MAPPINGS,
    JOBS_GET_TRANSPORT_EXEMPTIONS,
    JOBS_LIST_REQUEST_FIELD_MAPPINGS,
    JOBS_LIST_RESPONSE_FIELD_MAPPINGS,
    JOBS_LIST_TRANSPORT_EXEMPTIONS,
    JOBS_RESUME_CLI_OPTION_EXEMPTION_REASONS,
    JOBS_RESUME_REQUEST_FIELD_MAPPINGS,
    JOBS_RESUME_RESPONSE_FIELD_MAPPINGS,
    JOBS_RESUME_TRANSPORT_EXEMPTIONS,
    KEYS_CREATE_CLI_OPTION_EXEMPTION_REASONS,
    KEYS_CREATE_REQUEST_FIELD_MAPPINGS,
    KEYS_CREATE_RESPONSE_FIELD_MAPPINGS,
    KEYS_CREATE_TRANSPORT_EXEMPTIONS,
    KEYS_LIST_CLI_OPTION_EXEMPTION_REASONS,
    KEYS_LIST_REQUEST_FIELD_MAPPINGS,
    KEYS_LIST_RESPONSE_FIELD_MAPPINGS,
    KEYS_LIST_TRANSPORT_EXEMPTIONS,
    KEYS_REVOKE_CLI_OPTION_EXEMPTION_REASONS,
    KEYS_REVOKE_REQUEST_FIELD_MAPPINGS,
    KEYS_REVOKE_RESPONSE_FIELD_MAPPINGS,
    KEYS_REVOKE_TRANSPORT_EXEMPTIONS,
    KEYS_ROTATE_CLI_OPTION_EXEMPTION_REASONS,
    KEYS_ROTATE_REQUEST_FIELD_MAPPINGS,
    KEYS_ROTATE_RESPONSE_FIELD_MAPPINGS,
    KEYS_ROTATE_TRANSPORT_EXEMPTIONS,
    METADATA_REINDEX_REQUEST_FIELD_MAPPINGS,
    METADATA_REINDEX_RESPONSE_FIELD_MAPPINGS,
    METADATA_REINDEX_TRANSPORT_EXEMPTIONS,
    REINDEX_REQUEST_FIELD_MAPPINGS,
    REINDEX_RESPONSE_FIELD_MAPPINGS,
    REINDEX_TRANSPORT_EXEMPTIONS,
    REQUEST_FIELD_MAPPINGS,
    RESPONSE_FIELD_MAPPINGS,
    ROUTE_REQUEST_FIELD_MAPPINGS,
    ROUTE_RESPONSE_FIELD_MAPPINGS,
    SWC_REQUEST_FIELD_MAPPINGS,
    SWC_RESPONSE_FIELD_MAPPINGS,
    TRANSPORT_EXEMPTIONS,
)

_MISSING = FieldParityFailure.MISSING_ON_SURFACE
_UNMAPPED = FieldParityFailure.UNMAPPED_SURFACE_FIELD
_INVALID = FieldParityFailure.INVALID_WAIVER

# ---------------------------------------------------------------------------
# Synthetic mappings and field sets (the failure kinds are tested without the real mapping)
# ---------------------------------------------------------------------------

_ROWS: list[dict[str, Any]] = [
    {"command_field": "query", "rest_field": "query", "mcp_param": "query", "cli_option": "query"},
    {"command_field": "top_k", "rest_field": "top_k", "mcp_param": "top_k", "cli_option": "--top-k"},
]
_LIVE: LiveFields = {
    Surface.COMMAND: frozenset({"query", "top_k"}),
    Surface.REST: frozenset({"query", "top_k"}),
    Surface.MCP: frozenset({"query", "top_k"}),
    Surface.CLI: frozenset({"query", "--top-k", "--json"}),
}
_EXEMPT: dict[str, Any] = {"cli_options": ["--json"]}


def _without(live: LiveFields, surface: Surface, name: str) -> LiveFields:
    return {**live, surface: live[surface] - {name}}


def _with(live: LiveFields, surface: Surface, name: str) -> LiveFields:
    return {**live, surface: live[surface] | {name}}


def _waived(row: dict[str, Any], *surfaces: str, reason: str | None = "agreed") -> dict[str, Any]:
    """*row* with the field dropped from *surfaces* and a waiver over them."""
    keys = {"rest": "rest_field", "mcp": "mcp_param", "cli": "cli_option"}
    waived = {**row, "waived_surfaces": list(surfaces), "waiver_reason": reason}
    for surface in surfaces:
        waived.pop(keys[surface], None)
    return waived


def test_fully_mapped_fields_pass() -> None:
    """Positive control: a verifier that always fails could not satisfy the failure tests below."""
    assert verify_request(_ROWS, _LIVE, _EXEMPT) == []


@pytest.mark.parametrize("surface", [Surface.REST, Surface.MCP, Surface.CLI])
def test_field_missing_from_a_surface_fails(surface: Surface) -> None:
    name = {Surface.REST: "top_k", Surface.MCP: "top_k", Surface.CLI: "--top-k"}[surface]

    findings = verify_request(_ROWS, _without(_LIVE, surface, name), _EXEMPT)

    assert findings == [FieldParityFinding(_MISSING, surface, "top_k")]


@pytest.mark.parametrize("surface", [Surface.REST, Surface.MCP, Surface.CLI])
def test_field_with_no_name_on_a_surface_and_no_waiver_fails(surface: Surface) -> None:
    key = {Surface.REST: "rest_field", Surface.MCP: "mcp_param", Surface.CLI: "cli_option"}[surface]
    name = {Surface.REST: "top_k", Surface.MCP: "top_k", Surface.CLI: "--top-k"}[surface]
    rows = [_ROWS[0], {k: v for k, v in _ROWS[1].items() if k != key}]

    findings = verify_request(rows, _LIVE, _EXEMPT)

    # the surface carries the name, but no mapping claims it: the field is missing and the surface field maps to nothing
    assert findings == [FieldParityFinding(_MISSING, surface, "top_k"), FieldParityFinding(_UNMAPPED, surface, name)]


@pytest.mark.parametrize(
    ("surface", "name"),
    [(Surface.REST, "extra"), (Surface.MCP, "extra"), (Surface.CLI, "--extra"), (Surface.CLI, "extra_arg")],
)
def test_surface_field_that_maps_to_nothing_fails(surface: Surface, name: str) -> None:
    findings = verify_request(_ROWS, _with(_LIVE, surface, name), _EXEMPT)

    assert findings == [FieldParityFinding(_UNMAPPED, surface, name)]


def test_exempt_transport_options_map_to_nothing_without_a_finding() -> None:
    assert "--json" in _LIVE[Surface.CLI]
    assert verify_request(_ROWS, _LIVE, _EXEMPT) == []


def test_an_unlisted_transport_option_fails_and_an_exemption_covers_the_cli_only() -> None:
    live = _with(_with(_LIVE, Surface.CLI, "--verbose"), Surface.REST, "--json")

    findings = verify_request(_ROWS, live, _EXEMPT)

    assert findings == [
        FieldParityFinding(_UNMAPPED, Surface.REST, "--json"),
        FieldParityFinding(_UNMAPPED, Surface.CLI, "--verbose"),
    ]


def test_command_field_without_a_mapping_fails() -> None:
    findings = verify_request(_ROWS, _with(_LIVE, Surface.COMMAND, "hyde"), _EXEMPT)

    assert findings == [FieldParityFinding(_UNMAPPED, Surface.COMMAND, "hyde")]


def test_mapping_of_a_command_field_that_no_longer_exists_fails() -> None:
    findings = verify_request(_ROWS, _without(_LIVE, Surface.COMMAND, "top_k"), _EXEMPT)

    assert findings == [FieldParityFinding(_MISSING, Surface.COMMAND, "top_k")]


def test_a_valid_waiver_covers_the_surfaces_it_names() -> None:
    rows = [_ROWS[0], _waived(_ROWS[1], "mcp", "cli")]
    live = _without(_without(_LIVE, Surface.MCP, "top_k"), Surface.CLI, "--top-k")

    assert verify_request(rows, live, _EXEMPT) == []


def test_a_waiver_does_not_cover_a_surface_it_does_not_name() -> None:
    rows = [_ROWS[0], _waived(_ROWS[1], "mcp")]
    live = _without(_without(_LIVE, Surface.MCP, "top_k"), Surface.CLI, "--top-k")

    assert verify_request(rows, live, _EXEMPT) == [FieldParityFinding(_MISSING, Surface.CLI, "top_k")]


@pytest.mark.parametrize(
    "waiver",
    [
        pytest.param({"waived_surfaces": [], "waiver_reason": "agreed"}, id="empty-surface-list"),
        pytest.param({"waiver_reason": "agreed"}, id="no-surface-list"),
        pytest.param({"waived_surfaces": ["mcp"], "waiver_reason": ""}, id="empty-reason"),
        pytest.param({"waived_surfaces": ["mcp"], "waiver_reason": "   "}, id="blank-reason"),
        pytest.param({"waived_surfaces": ["mcp"]}, id="no-reason"),
        pytest.param({"waived_surfaces": ["mcp"], "waiver_reason": None}, id="null-reason"),
    ],
)
def test_waiver_without_surfaces_or_without_a_reason_is_invalid_and_covers_nothing(waiver: dict[str, Any]) -> None:
    row = {k: v for k, v in _ROWS[1].items() if k != "mcp_param"} | waiver
    live = _without(_LIVE, Surface.MCP, "top_k")

    findings = verify_request([_ROWS[0], row], live, _EXEMPT)

    assert FieldParityFinding(_INVALID, Surface.COMMAND, "top_k") in findings
    assert FieldParityFinding(_MISSING, Surface.MCP, "top_k") in findings


def test_waiver_naming_a_surface_that_carries_the_field_is_invalid() -> None:
    row = {**_ROWS[1], "waived_surfaces": ["rest"], "waiver_reason": "agreed"}

    assert verify_request([_ROWS[0], row], _LIVE, _EXEMPT) == [FieldParityFinding(_INVALID, Surface.REST, "top_k")]


def test_waiver_naming_the_command_surface_is_invalid() -> None:
    row = {**_ROWS[1], "waived_surfaces": ["command"], "waiver_reason": "agreed"}

    assert verify_request([_ROWS[0], row], _LIVE, _EXEMPT) == [FieldParityFinding(_INVALID, Surface.COMMAND, "top_k")]


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        pytest.param(
            [{**_ROWS[0], "waived_surfaces": ["shim"], "waiver_reason": "agreed"}], "unknown surface", id="unknown-surface"
        ),
        pytest.param([{**_ROWS[0], "rest_fied": "top_k"}], "unknown key", id="misspelled-key"),
        pytest.param([{"rest_field": "query"}], "missing key", id="no-source-field"),
        pytest.param([_ROWS[0], dict(_ROWS[0])], "duplicate", id="duplicate-source-field"),
    ],
)
def test_malformed_mapping_is_an_error_not_a_finding(rows: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        verify_request(rows, _LIVE, _EXEMPT)


def test_waiver_with_an_empty_surface_list_and_no_reason_is_still_an_invalid_waiver() -> None:
    row = {k: v for k, v in _ROWS[1].items() if k != "mcp_param"} | {"waived_surfaces": []}
    live = _without(_LIVE, Surface.MCP, "top_k")

    findings = verify_request([_ROWS[0], row], live, _EXEMPT)

    assert findings == [
        FieldParityFinding(_INVALID, Surface.COMMAND, "top_k"),
        FieldParityFinding(_MISSING, Surface.MCP, "top_k"),
    ]


# ---------------------------------------------------------------------------
# The response side
# ---------------------------------------------------------------------------

_RESPONSE_ROWS: list[dict[str, Any]] = [
    {"result_field": "acl_filtered", "rest_field": "acl_filtered", "mcp_field": "acl_filtered"},
    {"result_field": "include_metadata", "waived_surfaces": ["rest", "mcp"], "waiver_reason": "request flag, not echoed"},
]
_RESPONSE_LIVE: LiveFields = {
    Surface.COMMAND: frozenset({"acl_filtered", "include_metadata"}),
    Surface.REST: frozenset({"acl_filtered"}),
    Surface.MCP: frozenset({"acl_filtered"}),
}


def test_fully_mapped_response_fields_pass() -> None:
    assert verify_response(_RESPONSE_ROWS, _RESPONSE_LIVE) == []


@pytest.mark.parametrize("surface", [Surface.REST, Surface.MCP])
def test_result_field_missing_from_a_response_fails(surface: Surface) -> None:
    findings = verify_response(_RESPONSE_ROWS, _without(_RESPONSE_LIVE, surface, "acl_filtered"))

    assert findings == [FieldParityFinding(_MISSING, surface, "acl_filtered")]


@pytest.mark.parametrize("surface", [Surface.REST, Surface.MCP])
def test_response_field_that_maps_to_nothing_fails(surface: Surface) -> None:
    findings = verify_response(_RESPONSE_ROWS, _with(_RESPONSE_LIVE, surface, "extra"))

    assert findings == [FieldParityFinding(_UNMAPPED, surface, "extra")]


def test_result_field_without_a_mapping_fails() -> None:
    findings = verify_response(_RESPONSE_ROWS, _with(_RESPONSE_LIVE, Surface.COMMAND, "applied_filters"))

    assert findings == [FieldParityFinding(_UNMAPPED, Surface.COMMAND, "applied_filters")]


@pytest.mark.parametrize("waiver", [{"waived_surfaces": ["rest"]}, {"waived_surfaces": [], "waiver_reason": "agreed"}])
def test_response_waiver_without_a_reason_or_surfaces_is_invalid(waiver: dict[str, Any]) -> None:
    rows = [_RESPONSE_ROWS[0], {"result_field": "include_metadata", **waiver}]

    assert FieldParityFinding(_INVALID, Surface.COMMAND, "include_metadata") in verify_response(rows, _RESPONSE_LIVE)


def test_response_waiver_naming_the_cli_is_invalid() -> None:
    """The CLI's ``--json`` prints the REST body, so it is no response surface of its own."""
    rows = [_RESPONSE_ROWS[0], {**_RESPONSE_ROWS[1], "waived_surfaces": ["rest", "mcp", "cli"]}]

    assert verify_response(rows, _RESPONSE_LIVE) == [FieldParityFinding(_INVALID, Surface.CLI, "include_metadata")]


# ---------------------------------------------------------------------------
# The walker that names a model's fields
# ---------------------------------------------------------------------------


@dataclass
class _Leg:
    name: str
    weight: float


class _Envelope(BaseModel):
    legs: list[_Leg]
    best: _Leg | None = None
    note: str | None = None
    tags: dict[str, str] = Field(default_factory=dict)


@dataclass
class _Empty:
    pass


@dataclass
class _HoldsEmpty:
    empty: _Empty


@dataclass
class _TwoModels:
    either: _Leg | _Empty


class _Aliased(BaseModel):
    wire: str = Field(default="", serialization_alias="renamed")


def test_leaf_names_are_dotted_paths_with_a_list_mark_and_plain_containers_are_leaves() -> None:
    assert leaf_names(_Envelope) == {"legs[].name", "legs[].weight", "best.name", "best.weight", "note", "tags"}


def test_a_nested_model_without_fields_is_named_by_its_container() -> None:
    assert leaf_names(_HoldsEmpty) == {"empty"}


def test_a_field_holding_two_models_is_an_error_not_a_silently_dropped_one() -> None:
    with pytest.raises(ValueError, match="more than one model"):
        leaf_names(_TwoModels)


def test_a_field_with_an_alias_is_an_error_because_the_wire_name_is_not_the_attribute_name() -> None:
    with pytest.raises(ValueError, match="alias"):
        leaf_names(_Aliased)


# ---------------------------------------------------------------------------
# The live schemas
# ---------------------------------------------------------------------------

_LIVE_GROUP = pytest.mark.xdist_group("parity-live")  # one worker builds the live surfaces once (``--dist=loadgroup``)


@pytest.fixture(scope="module")
def live_request_fields() -> LiveFields:
    return collect_request_fields(SEARCH_SURFACES)


@pytest.fixture(scope="module")
def live_response_fields() -> LiveFields:
    return collect_response_fields(SEARCH_SURFACES)


@_LIVE_GROUP
def test_live_command_fields_are_the_leaves_of_the_command_with_its_filters_nested(live_request_fields: LiveFields) -> None:
    assert live_request_fields[Surface.COMMAND] == {
        "query",
        "collection",
        "collections",
        "top_k",
        "filters.file_type",
        "filters.source_path_prefix",
        "filters.source_path_glob",
        "filters.indexed_after",
        "filters.indexed_before",
        "filters.language",
        "filters.include_metadata",
        "include_metadata",
        "hyde",
        "rag_fusion",
        "graph_mode",
        "scope_filter",
        "acl_context",
    }


@_LIVE_GROUP
def test_live_rest_fields_nest_the_filters_and_mcp_fields_are_flat(live_request_fields: LiveFields) -> None:
    rest = live_request_fields[Surface.REST]
    mcp = live_request_fields[Surface.MCP]

    assert {"filters.file_type", "filters.include_metadata", "include_metadata", "top_k"} <= rest
    assert "filters" not in rest
    assert {"file_type", "include_metadata", "top_k", "acl_context", "query"} <= mcp
    assert not any(name.startswith("filters") for name in mcp)


@_LIVE_GROUP
def test_live_cli_fields_are_the_options_and_the_query_argument_without_help(live_request_fields: LiveFields) -> None:
    cli = live_request_fields[Surface.CLI]

    assert {"query", "--collection", "--top-k", "--include-metadata", "--json", "--api-url", "--api-key"} <= cli
    assert "--help" not in cli


@_LIVE_GROUP
def test_live_response_fields_nest_results_excluded_collections_and_applied_filters(
    live_response_fields: LiveFields,
) -> None:
    for surface in (Surface.REST, Surface.MCP):
        names = live_response_fields[surface]
        assert {
            "acl_filtered",
            "results[].doc_id",
            "results[].acl_gate.source",
            "excluded_collections[].name",
            "applied_filters.file_type",
        } <= names, surface
        assert not {"results", "excluded_collections", "applied_filters", "results[].acl_gate"} & names, surface
    assert {"results[].result.doc_id", "results[].acl_gate.warnings", "include_metadata"} <= live_response_fields[
        Surface.COMMAND
    ]


# ---------------------------------------------------------------------------
# The real mapping against the live tree
# ---------------------------------------------------------------------------


@_LIVE_GROUP
def test_field_parity_passes_on_the_real_tree(live_request_fields: LiveFields, live_response_fields: LiveFields) -> None:
    """Every command and result field is mapped or waived, and no surface field maps to nothing, bar the transport options (S41)."""
    assert verify_request(REQUEST_FIELD_MAPPINGS, live_request_fields, TRANSPORT_EXEMPTIONS) == []
    assert verify_response(RESPONSE_FIELD_MAPPINGS, live_response_fields) == []


@_LIVE_GROUP
@pytest.mark.parametrize(("surface", "name"), [(Surface.REST, "top_k"), (Surface.MCP, "top_k"), (Surface.CLI, "--top-k")])
def test_field_parity_fails_on_a_field_missing_from_a_surface(
    live_request_fields: LiveFields, surface: Surface, name: str
) -> None:
    """A fake surface without ``top_k``."""
    findings = verify_request(
        REQUEST_FIELD_MAPPINGS, _without(live_request_fields, surface, name), TRANSPORT_EXEMPTIONS
    )

    assert findings == [FieldParityFinding(_MISSING, surface, "top_k")]


@_LIVE_GROUP
def test_field_parity_fails_on_a_response_field_missing_from_a_surface(live_response_fields: LiveFields) -> None:
    findings = verify_response(
        RESPONSE_FIELD_MAPPINGS, _without(live_response_fields, Surface.MCP, "results[].acl_gate.source")
    )

    assert findings == [FieldParityFinding(_MISSING, Surface.MCP, "results[].acl_gate.source")]


@_LIVE_GROUP
@pytest.mark.parametrize(
    ("surface", "name"),
    [(Surface.REST, "extra"), (Surface.MCP, "extra"), (Surface.CLI, "--extra"), (Surface.CLI, "--json-lines")],
)
def test_field_parity_fails_on_a_surface_field_that_maps_to_nothing(
    live_request_fields: LiveFields, surface: Surface, name: str
) -> None:
    """Any new surface field fails, except the exempt transport options (``--json``, ``--api-url``, ``--api-key``)."""
    findings = verify_request(REQUEST_FIELD_MAPPINGS, _with(live_request_fields, surface, name), TRANSPORT_EXEMPTIONS)

    assert findings == [FieldParityFinding(_UNMAPPED, surface, name)]


@_LIVE_GROUP
def test_field_parity_fails_on_a_response_field_that_maps_to_nothing(live_response_fields: LiveFields) -> None:
    findings = verify_response(RESPONSE_FIELD_MAPPINGS, _with(live_response_fields, Surface.REST, "keyword_only"))

    assert findings == [FieldParityFinding(_UNMAPPED, Surface.REST, "keyword_only")]


def _row(rows: list[dict[str, Any]], key: str, field: str) -> dict[str, Any]:
    return next(row for row in rows if row[key] == field)


@_LIVE_GROUP
@pytest.mark.parametrize(
    "damage",
    [
        pytest.param({"waived_surfaces": []}, id="no-surfaces"),
        pytest.param({"waiver_reason": ""}, id="no-reason"),
        pytest.param({"waiver_reason": None}, id="null-reason"),
    ],
)
def test_field_parity_fails_on_an_invalid_waiver(live_request_fields: LiveFields, damage: dict[str, Any]) -> None:
    """No ``waived_surfaces`` or no reason on the real ``filters.include_metadata`` waiver."""
    rows = copy.deepcopy(REQUEST_FIELD_MAPPINGS)
    _row(rows, "command_field", "filters.include_metadata").update(damage)

    findings = verify_request(rows, live_request_fields, TRANSPORT_EXEMPTIONS)

    assert FieldParityFinding(_INVALID, Surface.COMMAND, "filters.include_metadata") in findings


@_LIVE_GROUP
def test_field_parity_fails_on_an_invalid_response_waiver(live_response_fields: LiveFields) -> None:
    rows = copy.deepcopy(RESPONSE_FIELD_MAPPINGS)
    _row(rows, "result_field", "include_metadata")["waiver_reason"] = ""

    findings = verify_response(rows, live_response_fields)

    assert FieldParityFinding(_INVALID, Surface.COMMAND, "include_metadata") in findings


def test_nested_filters_are_mapped_explicitly_to_nested_rest_properties_and_flat_mcp_and_cli_names() -> None:
    for name, cli in [
        ("file_type", "--file-type"),
        ("source_path_prefix", "--source-path-prefix"),
        ("source_path_glob", "--source-path-glob"),
        ("indexed_after", "--indexed-after"),
        ("indexed_before", "--indexed-before"),
        ("language", "--language"),
    ]:
        row = _row(REQUEST_FIELD_MAPPINGS, "command_field", f"filters.{name}")
        assert (row["rest_field"], row["mcp_param"], row["cli_option"]) == (f"filters.{name}", name, cli)


def test_the_two_include_metadata_flags_are_mapped_as_c9_says() -> None:
    """The top-level flag reaches REST, MCP and the CLI; ``filters.include_metadata`` reaches REST only (S41, S50)."""
    top = _row(REQUEST_FIELD_MAPPINGS, "command_field", "include_metadata")
    nested = _row(REQUEST_FIELD_MAPPINGS, "command_field", "filters.include_metadata")

    assert (top["rest_field"], top["mcp_param"], top["cli_option"]) == (
        "include_metadata",
        "include_metadata",
        "--include-metadata",
    )
    assert nested["rest_field"] == "filters.include_metadata"
    assert "mcp_param" not in nested and "cli_option" not in nested
    assert sorted(nested["waived_surfaces"]) == ["cli", "mcp"]
    assert "one include-metadata flag" in nested["waiver_reason"]


def test_the_one_cli_waiver_is_filters_include_metadata() -> None:
    """S50: the field-level check records exactly that one CLI waiver."""
    cli_waivers = [row["command_field"] for row in REQUEST_FIELD_MAPPINGS if "cli" in row.get("waived_surfaces", [])]

    assert cli_waivers == ["filters.include_metadata"]


def test_the_transport_exemptions_are_exactly_the_three_cli_options() -> None:
    assert TRANSPORT_EXEMPTIONS == {"cli_options": ["--json", "--api-url", "--api-key"]}


# ---------------------------------------------------------------------------
# Search with context (plan C10): the same checker over the second surface set, its own mapping tables
# ---------------------------------------------------------------------------

# Independent oracle: deliberately not imported from the import-free registry it checks.
_NEIGHBOUR_SIDES = ("context_before", "context_after")
_SWC_ACL_GATE_LEAVES = ("allowed_principals", "source", "sidecar_path", "warnings")
# The service's neighbour (``ChunkRecord``) leaves no wire surface carries: internal values, and raw ACL provenance.
_SWC_SERVICE_ONLY_NEIGHBOUR_LEAVES = (
    "vector",
    "scopes",
    "expires_at",
    "start_offset",
    "end_offset",
    "custom_score",
    "acl_source",
    "acl_sidecar_path",
    "acl_warning",
)


@pytest.fixture(scope="module")
def swc_live_request_fields() -> LiveFields:
    return collect_request_fields(SEARCH_WITH_CONTEXT_SURFACES)


@pytest.fixture(scope="module")
def swc_live_response_fields() -> LiveFields:
    return collect_response_fields(SEARCH_WITH_CONTEXT_SURFACES)


def _mentions(rows: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [row for row in rows if any(isinstance(value, str) and value == name for value in row.values())]


@_LIVE_GROUP
def test_swc_every_command_field_maps_to_rest_mcp_and_cli_or_a_recorded_waiver(
    swc_live_request_fields: LiveFields,
) -> None:
    """S43 and S31: nothing unmapped, and neither ``graph_mode`` nor ``collections`` exists or carries a waiver."""
    assert verify_request(SWC_REQUEST_FIELD_MAPPINGS, swc_live_request_fields, TRANSPORT_EXEMPTIONS) == []
    for removed in ("graph_mode", "collections"):
        assert _mentions(SWC_REQUEST_FIELD_MAPPINGS, removed) == []
        assert not any(removed in row.get("waiver_reason", "") for row in SWC_REQUEST_FIELD_MAPPINGS)
        assert not any(removed in name for names in swc_live_request_fields.values() for name in names), removed
    assert "context_window" in swc_live_request_fields[Surface.COMMAND]
    assert _row(SWC_REQUEST_FIELD_MAPPINGS, "command_field", "context_window") == {
        "command_field": "context_window",
        "rest_field": "context_window",
        "mcp_param": "context_window",
        "cli_option": "--context-window",
    }


@_LIVE_GROUP
def test_swc_response_paths_including_nested_neighbour_paths_map_across_rest_and_mcp(
    swc_live_response_fields: LiveFields,
) -> None:
    """S43: hit paths, the ``acl_gate`` leaves under ``result`` and the neighbour paths map on REST and MCP."""
    assert verify_response(SWC_RESPONSE_FIELD_MAPPINGS, swc_live_response_fields) == []
    for surface in (Surface.REST, Surface.MCP):
        names = swc_live_response_fields[surface]
        for side in _NEIGHBOUR_SIDES:
            assert f"results[].{side}[].chunk_id" in names, surface
            assert f"results[].{side}[].acl" in names, surface
        assert "results[].result.doc_id" in names, surface
    for leaf in _SWC_ACL_GATE_LEAVES:
        for surface in (Surface.REST, Surface.MCP):
            assert f"results[].result.acl_gate.{leaf}" in swc_live_response_fields[surface], (surface, leaf)
            assert f"results[].acl_gate.{leaf}" not in swc_live_response_fields[surface], (surface, leaf)
        row = _row(SWC_RESPONSE_FIELD_MAPPINGS, "result_field", f"results[].acl_gate.{leaf}")
        assert row["rest_field"] == row["mcp_field"] == f"results[].result.acl_gate.{leaf}"
    for removed in ("excluded_collections[].name", "graph_expansion_applied", "ppr_entities_matched"):
        assert _mentions(SWC_RESPONSE_FIELD_MAPPINGS, removed) == []


@_LIVE_GROUP
def test_swc_service_only_neighbour_fields_carry_waivers_with_a_reason(
    swc_live_response_fields: LiveFields,
) -> None:
    """S43: the vector, scopes, expiry, offsets, custom score and ACL provenance of a neighbour are waived on REST and MCP."""
    for side in _NEIGHBOUR_SIDES:
        for leaf in _SWC_SERVICE_ONLY_NEIGHBOUR_LEAVES:
            path = f"results[].{side}[].{leaf}"
            row = _row(SWC_RESPONSE_FIELD_MAPPINGS, "result_field", path)
            assert sorted(row["waived_surfaces"]) == ["mcp", "rest"], path
            assert row["waiver_reason"].strip(), path
            assert "rest_field" not in row and "mcp_field" not in row, path
            assert path in swc_live_response_fields[Surface.COMMAND], path
            assert path not in swc_live_response_fields[Surface.REST] | swc_live_response_fields[Surface.MCP], path


@_LIVE_GROUP
def test_field_parity_fails_on_an_unmapped_swc_field(
    swc_live_request_fields: LiveFields, swc_live_response_fields: LiveFields
) -> None:
    """The negative control (S43): a new field on any swc surface, or a dropped neighbour row, is a finding."""
    assert verify_request(
        SWC_REQUEST_FIELD_MAPPINGS, _with(swc_live_request_fields, Surface.REST, "graph_mode"), TRANSPORT_EXEMPTIONS
    ) == [FieldParityFinding(_UNMAPPED, Surface.REST, "graph_mode")]
    assert verify_request(
        SWC_REQUEST_FIELD_MAPPINGS, _with(swc_live_request_fields, Surface.CLI, "--extra"), TRANSPORT_EXEMPTIONS
    ) == [FieldParityFinding(_UNMAPPED, Surface.CLI, "--extra")]
    assert verify_response(
        SWC_RESPONSE_FIELD_MAPPINGS,
        _with(swc_live_response_fields, Surface.MCP, "results[].context_before[].keyword_only"),
    ) == [FieldParityFinding(_UNMAPPED, Surface.MCP, "results[].context_before[].keyword_only")]
    dropped = [row for row in SWC_RESPONSE_FIELD_MAPPINGS if row["result_field"] != "results[].context_after[].chunk_id"]
    assert FieldParityFinding(_UNMAPPED, Surface.COMMAND, "results[].context_after[].chunk_id") in verify_response(
        dropped, swc_live_response_fields
    )


@_LIVE_GROUP
def test_swc_live_fields_are_the_command_leaves_flat_mcp_and_the_cli_options(
    swc_live_request_fields: LiveFields,
) -> None:
    """The live shape the SWC mapping rests on: no ``collections``/``graph_mode``, nested REST filters, flat MCP, CLI transport options."""
    assert swc_live_request_fields[Surface.COMMAND] == {
        "query",
        "collection",
        "top_k",
        "context_window",
        "filters.file_type",
        "filters.source_path_prefix",
        "filters.source_path_glob",
        "filters.indexed_after",
        "filters.indexed_before",
        "filters.language",
        "filters.include_metadata",
        "include_metadata",
        "hyde",
        "rag_fusion",
        "scope_filter",
        "acl_context",
    }
    rest = swc_live_request_fields[Surface.REST]
    mcp = swc_live_request_fields[Surface.MCP]
    cli = swc_live_request_fields[Surface.CLI]
    assert "filters.file_type" in rest and "filters" not in rest
    assert {"context_window", "file_type", "query"} <= mcp
    assert not any(name.startswith("filters") for name in mcp)
    assert {"query", "--collection", "--context-window", "--json", "--api-url", "--api-key"} <= cli
    assert "--help" not in cli


@_LIVE_GROUP
def test_swc_transport_options_are_exempt_only_through_the_exemption_set(swc_live_request_fields: LiveFields) -> None:
    """Without the exemption set the three CLI transport options are exactly the unmapped findings."""
    findings = verify_request(SWC_REQUEST_FIELD_MAPPINGS, swc_live_request_fields, {})

    assert sorted(finding.field for finding in findings) == sorted(TRANSPORT_EXEMPTIONS["cli_options"])
    assert {finding.surface for finding in findings} == {Surface.CLI}
    assert {finding.failure for finding in findings} == {_UNMAPPED}


@_LIVE_GROUP
def test_field_parity_fails_on_an_swc_field_missing_from_a_surface(
    swc_live_request_fields: LiveFields, swc_live_response_fields: LiveFields
) -> None:
    """The mapping tables reach the missing-field failure: no ``--context-window``, no neighbour ``acl``."""
    assert verify_request(
        SWC_REQUEST_FIELD_MAPPINGS,
        _without(swc_live_request_fields, Surface.CLI, "--context-window"),
        TRANSPORT_EXEMPTIONS,
    ) == [FieldParityFinding(_MISSING, Surface.CLI, "context_window")]
    assert verify_response(
        SWC_RESPONSE_FIELD_MAPPINGS, _without(swc_live_response_fields, Surface.REST, "results[].context_after[].acl")
    ) == [FieldParityFinding(_MISSING, Surface.REST, "results[].context_after[].acl")]


# ---------------------------------------------------------------------------
# One source leaf feeding several wire fields (a derived wire field, explain's ``score``)
# ---------------------------------------------------------------------------

_FEEDS_TWO: list[dict[str, Any]] = [
    {"result_field": "rrf", "rest_field": ["breakdown.rrf", "score"], "mcp_field": ["breakdown.rrf", "score"]},
]
_FEEDS_TWO_LIVE: LiveFields = {
    Surface.COMMAND: frozenset({"rrf"}),
    Surface.REST: frozenset({"breakdown.rrf", "score"}),
    Surface.MCP: frozenset({"breakdown.rrf", "score"}),
}


def test_a_source_leaf_that_feeds_several_wire_fields_passes_when_every_one_is_carried() -> None:
    assert verify_response(_FEEDS_TWO, _FEEDS_TWO_LIVE) == []


@pytest.mark.parametrize("surface", [Surface.REST, Surface.MCP])
@pytest.mark.parametrize("name", ["breakdown.rrf", "score"])
def test_a_source_leaf_fails_when_any_of_its_wire_fields_is_missing(surface: Surface, name: str) -> None:
    assert verify_response(_FEEDS_TWO, _without(_FEEDS_TWO_LIVE, surface, name)) == [
        FieldParityFinding(_MISSING, surface, "rrf")
    ]


def test_a_wire_field_named_by_no_row_is_unmapped_even_beside_a_multi_name_row() -> None:
    assert verify_response(_FEEDS_TWO, _with(_FEEDS_TWO_LIVE, Surface.MCP, "extra")) == [
        FieldParityFinding(_UNMAPPED, Surface.MCP, "extra")
    ]


def test_an_empty_name_list_carries_nothing() -> None:
    rows = [{**_FEEDS_TWO[0], "rest_field": []}]
    assert verify_response(rows, _FEEDS_TWO_LIVE)[0] == FieldParityFinding(_MISSING, Surface.REST, "rrf")


# ---------------------------------------------------------------------------
# Explain (plan C10): the same checker over the third surface set, its own mapping tables
# ---------------------------------------------------------------------------

_EXPLAIN_REQUEST_FIELDS = (
    "query",
    "collection",
    "collections",
    "top_k",
    "rerank",
    "hyde",
    "rag_fusion",
    "graph_mode",
    "scope_filter",
)
# Independent oracle: the service-only leaves of the outcome, deliberately not imported from the import-free registry.
_EXPLAIN_SERVICE_ONLY_WAIVERS = (
    "results[].candidate.acl_source",
    "results[].candidate.acl_sidecar_path",
    "results[].candidate.acl_warning",
    "results[].candidate.scopes",
    "near_misses[].acl_source",
    "near_misses[].acl_sidecar_path",
    "near_misses[].acl_warning",
    "near_misses[].scopes",
    "near_misses[].text",
    "near_misses[].graph_provenance.steps[].chunk_id",
    "near_misses[].graph_provenance.steps[].community_id",
    "near_misses[].graph_provenance.steps[].entity",
    "near_misses[].graph_provenance.steps[].entity_id",
    "near_misses[].graph_provenance.steps[].relationship",
)


@pytest.fixture(scope="module")
def explain_live_request_fields() -> LiveFields:
    return collect_request_fields(EXPLAIN_SURFACES)


@pytest.fixture(scope="module")
def explain_live_response_fields() -> LiveFields:
    return collect_response_fields(EXPLAIN_SURFACES)


def _mentions_substring(rows: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    return [row for row in rows if any(isinstance(value, str) and text in value for value in row.values())]


@_LIVE_GROUP
def test_explain_request_fields_map_across_command_rest_mcp_and_cli(explain_live_request_fields: LiveFields) -> None:
    """S47: the nine request fields map with no waiver; ``rerank`` is the CLI's ``--no-rerank`` (Q15); no filters, no metadata flag, no ACL context."""
    assert verify_request(EXPLAIN_REQUEST_FIELD_MAPPINGS, explain_live_request_fields, TRANSPORT_EXEMPTIONS) == []
    assert explain_live_request_fields[Surface.COMMAND] == set(_EXPLAIN_REQUEST_FIELDS)
    assert {row["command_field"] for row in EXPLAIN_REQUEST_FIELD_MAPPINGS} == set(_EXPLAIN_REQUEST_FIELDS)
    assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in EXPLAIN_REQUEST_FIELD_MAPPINGS)
    assert _row(EXPLAIN_REQUEST_FIELD_MAPPINGS, "command_field", "rerank") == {
        "command_field": "rerank",
        "rest_field": "rerank",
        "mcp_param": "rerank",
        "cli_option": "--no-rerank",
    }
    for name in ("filters", "include_metadata", "acl_context"):
        assert not any(name in field for live in explain_live_request_fields.values() for field in live), name
        assert _mentions_substring(EXPLAIN_REQUEST_FIELD_MAPPINGS, name) == []


@_LIVE_GROUP
def test_explain_live_request_fields_are_flat_and_the_cli_collection_option_fills_both_selectors(
    explain_live_request_fields: LiveFields,
) -> None:
    assert explain_live_request_fields[Surface.REST] == set(_EXPLAIN_REQUEST_FIELDS)
    assert explain_live_request_fields[Surface.MCP] == set(_EXPLAIN_REQUEST_FIELDS)
    assert explain_live_request_fields[Surface.CLI] == {
        "query",
        "--collection",
        "--top-k",
        "--no-rerank",
        "--hyde",
        "--rag-fusion",
        "--graph-mode",
        "--scope-filter",
        "--json",
        "--api-url",
        "--api-key",
    }
    for field in ("collection", "collections"):
        assert _row(EXPLAIN_REQUEST_FIELD_MAPPINGS, "command_field", field)["cli_option"] == "--collection"


@_LIVE_GROUP
def test_explain_mcp_response_model_is_the_rest_response_model() -> None:
    """Q2: the surface set declares REST's ``ExplainResponse`` as the MCP tool's response model (this pins the declaration, not the tool body)."""
    assert EXPLAIN_SURFACES.mcp_response is EXPLAIN_SURFACES.rest_response
    assert EXPLAIN_SURFACES.mcp_tool == "explain"
    assert EXPLAIN_SURFACES.cli_command == "explain"


@_LIVE_GROUP
def test_explain_response_leaves_match_outcome_rest_and_mcp_with_reasoned_waivers(
    explain_live_response_fields: LiveFields,
) -> None:
    """S47: every outcome leaf maps to REST and MCP or carries a reasoned waiver; the render renames candidate to the wire's flat names."""
    assert verify_response(EXPLAIN_RESPONSE_FIELD_MAPPINGS, explain_live_response_fields) == []
    for row in EXPLAIN_RESPONSE_FIELD_MAPPINGS:
        if "waived_surfaces" in row:
            assert str(row.get("waiver_reason") or "").strip(), row["result_field"]
    assert explain_live_response_fields[Surface.REST] == explain_live_response_fields[Surface.MCP]
    row = _row(EXPLAIN_RESPONSE_FIELD_MAPPINGS, "result_field", "results[].candidate.doc_id")
    assert row["rest_field"] == row["mcp_field"] == "results[].doc_id"
    row = _row(EXPLAIN_RESPONSE_FIELD_MAPPINGS, "result_field", "near_misses[].score_breakdown.fts_rank")
    assert row["rest_field"] == row["mcp_field"] == "near_misses[].breakdown.fts_rank"
    row = _row(EXPLAIN_RESPONSE_FIELD_MAPPINGS, "result_field", "results[].acl_gate.warnings")
    assert row["rest_field"] == row["mcp_field"] == "results[].acl_gate.warnings"


@_LIVE_GROUP
def test_explain_final_scores_are_wire_fields_derived_from_the_breakdown(explain_live_response_fields: LiveFields) -> None:
    """The wire ``score`` of a result and of a near-miss is derived (reranker score, else RRF score): both breakdown rows feed it."""
    for owner in ("results[]", "near_misses[]"):
        assert f"{owner}.score" in explain_live_response_fields[Surface.REST]
        assert f"{owner}.score" not in explain_live_response_fields[Surface.COMMAND]
    for source, wire in (("results[].candidate", "results[]"), ("near_misses[]", "near_misses[]")):
        for leaf in ("reranker_score", "rrf_score"):
            row = _row(EXPLAIN_RESPONSE_FIELD_MAPPINGS, "result_field", f"{source}.score_breakdown.{leaf}")
            assert row["rest_field"] == row["mcp_field"] == [f"{wire}.breakdown.{leaf}", f"{wire}.score"]


@_LIVE_GROUP
def test_explain_service_only_leaves_carry_waivers_with_a_reason(explain_live_response_fields: LiveFields) -> None:
    """S47: each service-only leaf is waived on REST and MCP with its own reason, and no other row is a waiver."""
    waived = {row["result_field"] for row in EXPLAIN_RESPONSE_FIELD_MAPPINGS if "waived_surfaces" in row}
    assert waived == set(_EXPLAIN_SERVICE_ONLY_WAIVERS)
    for path in _EXPLAIN_SERVICE_ONLY_WAIVERS:
        row = _row(EXPLAIN_RESPONSE_FIELD_MAPPINGS, "result_field", path)
        assert sorted(row["waived_surfaces"]) == ["mcp", "rest"], path
        assert row["waiver_reason"].strip(), path
        assert "rest_field" not in row and "mcp_field" not in row, path
        assert path in explain_live_response_fields[Surface.COMMAND], path
        assert path not in explain_live_response_fields[Surface.REST] | explain_live_response_fields[Surface.MCP], path


@_LIVE_GROUP
def test_field_parity_fails_on_an_unmapped_or_missing_explain_field(
    explain_live_request_fields: LiveFields, explain_live_response_fields: LiveFields
) -> None:
    """The negative control (S47): a new field on any explain surface, a missing one, or a dropped row is a finding."""
    assert verify_request(
        EXPLAIN_REQUEST_FIELD_MAPPINGS, _with(explain_live_request_fields, Surface.REST, "filters.language"), TRANSPORT_EXEMPTIONS
    ) == [FieldParityFinding(_UNMAPPED, Surface.REST, "filters.language")]
    assert verify_request(
        EXPLAIN_REQUEST_FIELD_MAPPINGS, _with(explain_live_request_fields, Surface.CLI, "--extra"), TRANSPORT_EXEMPTIONS
    ) == [FieldParityFinding(_UNMAPPED, Surface.CLI, "--extra")]
    assert verify_request(
        EXPLAIN_REQUEST_FIELD_MAPPINGS, _without(explain_live_request_fields, Surface.CLI, "--no-rerank"), TRANSPORT_EXEMPTIONS
    ) == [FieldParityFinding(_MISSING, Surface.CLI, "rerank")]
    assert verify_response(
        EXPLAIN_RESPONSE_FIELD_MAPPINGS, _with(explain_live_response_fields, Surface.MCP, "results[].text_hash")
    ) == [FieldParityFinding(_UNMAPPED, Surface.MCP, "results[].text_hash")]
    assert verify_response(
        EXPLAIN_RESPONSE_FIELD_MAPPINGS, _without(explain_live_response_fields, Surface.REST, "near_misses[].score")
    ) == [
        FieldParityFinding(_MISSING, Surface.REST, "near_misses[].score_breakdown.reranker_score"),
        FieldParityFinding(_MISSING, Surface.REST, "near_misses[].score_breakdown.rrf_score"),
    ]
    dropped = [row for row in EXPLAIN_RESPONSE_FIELD_MAPPINGS if row["result_field"] != "routing.chosen_collection"]
    assert verify_response(dropped, explain_live_response_fields) == [
        FieldParityFinding(_UNMAPPED, Surface.COMMAND, "routing.chosen_collection"),
        FieldParityFinding(_UNMAPPED, Surface.REST, "routing.chosen_collection"),
        FieldParityFinding(_UNMAPPED, Surface.MCP, "routing.chosen_collection"),
    ]


@_LIVE_GROUP
def test_explain_transport_options_are_exempt_only_through_the_exemption_set(explain_live_request_fields: LiveFields) -> None:
    findings = verify_request(EXPLAIN_REQUEST_FIELD_MAPPINGS, explain_live_request_fields, {})

    assert sorted(finding.field for finding in findings) == sorted(TRANSPORT_EXEMPTIONS["cli_options"])
    assert {finding.surface for finding in findings} == {Surface.CLI}


# ---------------------------------------------------------------------------
# Route (plan C10 of the route slice): the same checker over the fourth surface set, its own mapping tables
# ---------------------------------------------------------------------------

_ROUTE_REQUEST_FIELDS = ("query", "slots")
_ROUTE_RESPONSE_LEAVES = ("pre_context", "pinned_names", "routable_names", "decomposer_invoked")


@pytest.fixture(scope="module")
def route_live_request_fields() -> LiveFields:
    return collect_request_fields(ROUTE_SURFACES)


@pytest.fixture(scope="module")
def route_live_response_fields() -> LiveFields:
    return collect_response_fields(ROUTE_SURFACES)


@_LIVE_GROUP
def test_route_request_fields_map_across_command_rest_mcp_and_cli(route_live_request_fields: LiveFields) -> None:
    """S37: ``query`` and ``slots`` map with no waiver; ``slots`` is the CLI's ``--slots``; the MCP tool and REST carry the same two."""
    assert verify_request(ROUTE_REQUEST_FIELD_MAPPINGS, route_live_request_fields, TRANSPORT_EXEMPTIONS) == []
    assert route_live_request_fields[Surface.COMMAND] == set(_ROUTE_REQUEST_FIELDS)
    assert route_live_request_fields[Surface.REST] == set(_ROUTE_REQUEST_FIELDS)
    assert route_live_request_fields[Surface.MCP] == set(_ROUTE_REQUEST_FIELDS)
    assert route_live_request_fields[Surface.CLI] == {"query", "--slots", "--json", "--api-url", "--api-key"}
    assert {row["command_field"] for row in ROUTE_REQUEST_FIELD_MAPPINGS} == set(_ROUTE_REQUEST_FIELDS)
    assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in ROUTE_REQUEST_FIELD_MAPPINGS)
    assert _row(ROUTE_REQUEST_FIELD_MAPPINGS, "command_field", "slots") == {
        "command_field": "slots",
        "rest_field": "slots",
        "mcp_param": "slots",
        "cli_option": "--slots",
    }


@_LIVE_GROUP
def test_route_surface_set_names_the_route_tool_command_and_the_shared_response_model() -> None:
    """Q5: the MCP tool returns REST's ``RouteResponse``; ``RouteOutcome``'s annotations resolve through ``typing.get_type_hints``."""
    import typing

    assert ROUTE_SURFACES.mcp_response is ROUTE_SURFACES.rest_response
    assert ROUTE_SURFACES.mcp_tool == "route"
    assert ROUTE_SURFACES.cli_command == "route"
    assert set(typing.get_type_hints(ROUTE_SURFACES.outcome)) == set(_ROUTE_RESPONSE_LEAVES)


@_LIVE_GROUP
def test_route_response_leaves_match_outcome_rest_and_mcp_without_waivers(route_live_response_fields: LiveFields) -> None:
    """S37: the four leaves are identical on the outcome, REST and MCP, and no row is a waiver."""
    assert verify_response(ROUTE_RESPONSE_FIELD_MAPPINGS, route_live_response_fields) == []
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert route_live_response_fields[surface] == set(_ROUTE_RESPONSE_LEAVES), surface
    assert {row["result_field"] for row in ROUTE_RESPONSE_FIELD_MAPPINGS} == set(_ROUTE_RESPONSE_LEAVES)
    assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in ROUTE_RESPONSE_FIELD_MAPPINGS)
    for leaf in _ROUTE_RESPONSE_LEAVES:
        assert _row(ROUTE_RESPONSE_FIELD_MAPPINGS, "result_field", leaf) == {
            "result_field": leaf,
            "rest_field": leaf,
            "mcp_field": leaf,
        }


@_LIVE_GROUP
def test_field_parity_fails_on_an_unmapped_or_missing_route_field(
    route_live_request_fields: LiveFields, route_live_response_fields: LiveFields
) -> None:
    """The negative control (S37): an extra or missing field on any route surface, or a dropped row, is a finding."""
    assert verify_request(
        ROUTE_REQUEST_FIELD_MAPPINGS, _with(route_live_request_fields, Surface.MCP, "top_k"), TRANSPORT_EXEMPTIONS
    ) == [FieldParityFinding(_UNMAPPED, Surface.MCP, "top_k")]
    assert verify_request(
        ROUTE_REQUEST_FIELD_MAPPINGS, _without(route_live_request_fields, Surface.CLI, "--slots"), TRANSPORT_EXEMPTIONS
    ) == [FieldParityFinding(_MISSING, Surface.CLI, "slots")]
    assert verify_response(
        ROUTE_RESPONSE_FIELD_MAPPINGS, _with(route_live_response_fields, Surface.REST, "extra")
    ) == [FieldParityFinding(_UNMAPPED, Surface.REST, "extra")]
    assert verify_response(
        ROUTE_RESPONSE_FIELD_MAPPINGS, _without(route_live_response_fields, Surface.MCP, "pre_context")
    ) == [FieldParityFinding(_MISSING, Surface.MCP, "pre_context")]


# ---------------------------------------------------------------------------
# Jobs (plan C9 of the jobs slice): the checker over one surface set per operation, its own mapping tables
# ---------------------------------------------------------------------------

# Independent oracles: deliberately not imported from the import-free registry they check.
_JOBS_LIST_REQUEST_FIELDS = ("status", "kind", "source", "limit", "cursor")
_JOB_LEAVES = (
    "job_id", "status", "created_at", "updated_at", "result", "error", "namespace", "progress", "source",
    "source_path", "collection", "retry_count", "output_path", "archive_path", "kind", "migrations_applied",
    "backup_confirmed", "job_type",
)  # fmt: skip
_JOBS_PAGE_FIELDS = ("next_cursor", "total")
_JOBS_LIST_CLI = {"--status", "--kind", "--source", "--limit", "--cursor", "--json", "--api-url", "--api-key"}
_JOBS_GET_CLI = {"job_id", "--json", "--wait", "--timeout", "--api-url", "--api-key"}


@pytest.fixture(scope="module")
def jobs_list_live_request_fields() -> LiveFields:
    return collect_jobs_request_fields(JOBS_LIST_SURFACES)


@pytest.fixture(scope="module")
def jobs_get_live_request_fields() -> LiveFields:
    return collect_jobs_request_fields(JOBS_GET_SURFACES)


@pytest.fixture(scope="module")
def jobs_list_live_response_fields() -> LiveFields:
    return collect_jobs_response_fields(JOBS_LIST_SURFACES)


@pytest.fixture(scope="module")
def jobs_get_live_response_fields() -> LiveFields:
    return collect_jobs_response_fields(JOBS_GET_SURFACES)


@_LIVE_GROUP
def test_jobs_list_request_fields_map_across_command_rest_mcp_and_cli(jobs_list_live_request_fields: LiveFields) -> None:
    """S31: the five list fields map with no waiver; REST reads them from the live OpenAPI document, the CLI from ``jobs list``."""
    live = jobs_list_live_request_fields
    assert verify_request(JOBS_LIST_REQUEST_FIELD_MAPPINGS, live, JOBS_LIST_TRANSPORT_EXEMPTIONS) == []
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert live[surface] == set(_JOBS_LIST_REQUEST_FIELDS), surface
    assert live[Surface.CLI] == _JOBS_LIST_CLI
    assert {row["command_field"] for row in JOBS_LIST_REQUEST_FIELD_MAPPINGS} == set(_JOBS_LIST_REQUEST_FIELDS)
    assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in JOBS_LIST_REQUEST_FIELD_MAPPINGS)
    assert _row(JOBS_LIST_REQUEST_FIELD_MAPPINGS, "command_field", "limit") == {
        "command_field": "limit",
        "rest_field": "limit",
        "mcp_param": "limit",
        "cli_option": "--limit",
    }


@_LIVE_GROUP
def test_jobs_get_request_field_and_response_leaves_match_render_rest_and_mcp_without_waivers(
    jobs_get_live_request_fields: LiveFields,
    jobs_get_live_response_fields: LiveFields,
    jobs_list_live_response_fields: LiveFields,
) -> None:
    """S31: ``job_id`` maps on all four surfaces; the 18 leaves of ``job_to_dict`` and the page's ``next_cursor`` and ``total`` match, no waiver."""
    assert verify_response(JOBS_LIST_RESPONSE_FIELD_MAPPINGS, jobs_list_live_response_fields) == []
    page = {f"items[].{leaf}" for leaf in _JOB_LEAVES} | set(_JOBS_PAGE_FIELDS)
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert jobs_list_live_response_fields[surface] == page, surface
    assert verify_request(JOBS_GET_REQUEST_FIELD_MAPPINGS, jobs_get_live_request_fields, JOBS_GET_TRANSPORT_EXEMPTIONS) == []
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert jobs_get_live_request_fields[surface] == {"job_id"}, surface
    assert jobs_get_live_request_fields[Surface.CLI] == _JOBS_GET_CLI

    assert verify_response(JOBS_GET_RESPONSE_FIELD_MAPPINGS, jobs_get_live_response_fields) == []
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert jobs_get_live_response_fields[surface] == set(_JOB_LEAVES), surface
    for rows in (
        JOBS_GET_REQUEST_FIELD_MAPPINGS,
        JOBS_GET_RESPONSE_FIELD_MAPPINGS,
        JOBS_LIST_REQUEST_FIELD_MAPPINGS,
        JOBS_LIST_RESPONSE_FIELD_MAPPINGS,
    ):
        assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in rows)


@_LIVE_GROUP
def test_the_jobs_harness_extension_catches_a_missing_option_a_missing_leaf_and_an_unreachable_rest_parameter(
    jobs_list_live_request_fields: LiveFields,
    jobs_get_live_request_fields: LiveFields,
    jobs_get_live_response_fields: LiveFields,
) -> None:
    """The negative control (S31): a missing CLI option, a missing or extra leaf, an unexempted option, and unreachable lookups fail."""
    assert verify_request(
        JOBS_LIST_REQUEST_FIELD_MAPPINGS,
        _without(jobs_list_live_request_fields, Surface.CLI, "--cursor"),
        JOBS_LIST_TRANSPORT_EXEMPTIONS,
    ) == [FieldParityFinding(_MISSING, Surface.CLI, "cursor")]
    assert verify_request(
        JOBS_LIST_REQUEST_FIELD_MAPPINGS,
        _without(jobs_list_live_request_fields, Surface.REST, "kind"),
        JOBS_LIST_TRANSPORT_EXEMPTIONS,
    ) == [FieldParityFinding(_MISSING, Surface.REST, "kind")]
    assert verify_request(
        JOBS_GET_REQUEST_FIELD_MAPPINGS, jobs_get_live_request_fields, JOBS_LIST_TRANSPORT_EXEMPTIONS
    ) == [
        FieldParityFinding(_UNMAPPED, Surface.CLI, "--timeout"),
        FieldParityFinding(_UNMAPPED, Surface.CLI, "--wait"),
    ]
    assert verify_response(
        JOBS_GET_RESPONSE_FIELD_MAPPINGS, _without(jobs_get_live_response_fields, Surface.MCP, "progress")
    ) == [FieldParityFinding(_MISSING, Surface.MCP, "progress")]
    assert verify_response(
        JOBS_GET_RESPONSE_FIELD_MAPPINGS, _with(jobs_get_live_response_fields, Surface.COMMAND, "ingest_options")
    ) == [FieldParityFinding(_UNMAPPED, Surface.COMMAND, "ingest_options")]
    with pytest.raises(LookupError):
        _rest_parameters("/jobs/unreachable", "get")
    with pytest.raises(LookupError):
        _rest_parameters("/jobs", "post")
    with pytest.raises(LookupError):
        _cli_nested_command_fields(("jobs", "status"))
    with pytest.raises(LookupError):
        _cli_nested_command_fields(("route", "list"))


def test_the_jobs_exemptions_are_per_operation_and_only_show_adds_wait_and_timeout() -> None:
    """The exemption dicts are per operation; the shared ``TRANSPORT_EXEMPTIONS`` pin stays; ``jobs show`` alone exempts ``--wait`` and ``--timeout``."""
    assert set(JOBS_LIST_TRANSPORT_EXEMPTIONS["cli_options"]) == set(TRANSPORT_EXEMPTIONS["cli_options"])
    assert set(JOBS_GET_TRANSPORT_EXEMPTIONS["cli_options"]) == set(TRANSPORT_EXEMPTIONS["cli_options"]) | {"--wait", "--timeout"}


@_LIVE_GROUP
def test_jobs_surface_sets_name_the_tools_commands_and_the_shared_response_models() -> None:
    """The MCP tools return REST's models (declared ``dict[str, Any]``), so the MCP column is pinned by declaration."""
    for surfaces, tool, command in (
        (JOBS_LIST_SURFACES, "list_jobs", ("jobs", "list")),
        (JOBS_GET_SURFACES, "get_job", ("jobs", "show")),
    ):
        assert surfaces.mcp_response is surfaces.rest_response
        assert surfaces.mcp_tool == tool
        assert surfaces.cli_command_path == command
    assert JOBS_LIST_SURFACES.is_page and not JOBS_GET_SURFACES.is_page


@_LIVE_GROUP
def test_the_jobs_collectors_read_a_new_rest_parameter_a_new_render_key_and_a_new_cli_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The collectors themselves (not just the checker) see a parameter, a key and an option added to the live sources."""
    import click

    from tests.parity import field_parity

    document = field_parity._live_openapi_document()
    extended = copy.deepcopy(document)
    extended["paths"]["/jobs"]["get"]["parameters"].append({"name": "extra", "in": "query"})
    extended["paths"]["/jobs"]["get"]["parameters"].append({"name": "x-header", "in": "header"})
    monkeypatch.setattr(field_parity, "_live_openapi_document", lambda: extended)
    rest = collect_jobs_request_fields(JOBS_LIST_SURFACES)[Surface.REST]
    assert rest == set(_JOBS_LIST_REQUEST_FIELDS) | {"extra"}

    real_job_to_dict = field_parity.job_to_dict
    monkeypatch.setattr(field_parity, "job_to_dict", lambda job: {**real_job_to_dict(job), "extra": 1})
    assert "extra" in collect_jobs_response_fields(JOBS_GET_SURFACES)[Surface.COMMAND]
    assert "items[].extra" in collect_jobs_response_fields(JOBS_LIST_SURFACES)[Surface.COMMAND]

    from archon_search.cli.jobs_cmd import list_cmd

    monkeypatch.setattr(list_cmd, "params", [*list_cmd.params, click.Option(["--extra"])])
    assert "--extra" in collect_jobs_request_fields(JOBS_LIST_SURFACES)[Surface.CLI]


def test_openapi_parameters_merge_path_level_ones_and_keep_only_query_and_path() -> None:
    document = {
        "paths": {
            "/x": {
                "parameters": [{"name": "shared", "in": "path"}],
                "get": {"parameters": [{"name": "q", "in": "query"}, {"name": "h", "in": "header"}, {"name": "c", "in": "cookie"}]},
            }
        }
    }

    assert field_parity_openapi_parameters(document, "/x", "get") == {"shared", "q"}


# ---------------------------------------------------------------------------
# Jobs resume and cancel (plan C9 of the job resume and cancel slice, S39): two more operations on the same resource
# ---------------------------------------------------------------------------

_JOBS_CONTROL_CLI = {"job_id", "--json", "--wait", "--timeout", "--api-url", "--api-key"}
_JOBS_CONTROL_EXEMPT_OPTIONS = {"--json", "--api-url", "--api-key", "--wait", "--timeout"}
_JOBS_CONTROL_OPERATIONS = (
    pytest.param(
        JOBS_RESUME_SURFACES,
        JOBS_RESUME_REQUEST_FIELD_MAPPINGS,
        JOBS_RESUME_RESPONSE_FIELD_MAPPINGS,
        JOBS_RESUME_TRANSPORT_EXEMPTIONS,
        id="resume",
    ),
    pytest.param(
        JOBS_CANCEL_SURFACES,
        JOBS_CANCEL_REQUEST_FIELD_MAPPINGS,
        JOBS_CANCEL_RESPONSE_FIELD_MAPPINGS,
        JOBS_CANCEL_TRANSPORT_EXEMPTIONS,
        id="cancel",
    ),
)


@_LIVE_GROUP
@pytest.mark.parametrize("surfaces, request_rows, response_rows, exemptions", _JOBS_CONTROL_OPERATIONS)
def test_resume_and_cancel_field_parity_on_the_real_tree(
    surfaces: JobsFieldParitySurfaces,
    request_rows: list[dict[str, Any]],
    response_rows: list[dict[str, Any]],
    exemptions: dict[str, list[str]],
) -> None:
    """S39: ``job_id`` maps across the command, the REST path parameter, the MCP input and the CLI argument, and the 18 response leaves across the render, REST and MCP; no field waiver."""
    request = collect_jobs_request_fields(surfaces)
    assert verify_request(request_rows, request, exemptions) == []
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert request[surface] == {"job_id"}, surface
    assert request[Surface.CLI] == _JOBS_CONTROL_CLI
    assert request_rows == [
        {"command_field": "job_id", "rest_field": "job_id", "mcp_param": "job_id", "cli_option": "job_id"}
    ]

    response = collect_jobs_response_fields(surfaces)
    assert verify_response(response_rows, response) == []
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert response[surface] == set(_JOB_LEAVES), surface
    assert {row["result_field"] for row in response_rows} == set(_JOB_LEAVES)
    for rows in (request_rows, response_rows):
        assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in rows)


@_LIVE_GROUP
@pytest.mark.parametrize("surfaces, request_rows, response_rows, exemptions", _JOBS_CONTROL_OPERATIONS)
def test_field_parity_flags_a_missing_cli_argument_for_resume_and_cancel(
    surfaces: JobsFieldParitySurfaces,
    request_rows: list[dict[str, Any]],
    response_rows: list[dict[str, Any]],
    exemptions: dict[str, list[str]],
) -> None:
    """The negative control (S39): a dropped CLI argument, REST or MCP input, a missing leaf, and a command field with no row all fail."""
    request = collect_jobs_request_fields(surfaces)
    response = collect_jobs_response_fields(surfaces)
    assert verify_request(request_rows, _without(request, Surface.CLI, "job_id"), exemptions) == [
        FieldParityFinding(_MISSING, Surface.CLI, "job_id")
    ]
    assert verify_request(request_rows, _without(request, Surface.REST, "job_id"), exemptions) == [
        FieldParityFinding(_MISSING, Surface.REST, "job_id")
    ]
    assert verify_request(request_rows, _without(request, Surface.MCP, "job_id"), exemptions) == [
        FieldParityFinding(_MISSING, Surface.MCP, "job_id")
    ]
    assert verify_request(request_rows, _with(request, Surface.COMMAND, "force"), exemptions) == [
        FieldParityFinding(_UNMAPPED, Surface.COMMAND, "force")
    ]
    assert verify_request(request_rows, request, {"cli_options": ["--json", "--api-url", "--api-key"]}) == [
        FieldParityFinding(_UNMAPPED, Surface.CLI, "--timeout"),
        FieldParityFinding(_UNMAPPED, Surface.CLI, "--wait"),
    ]
    assert verify_response(response_rows, _without(response, Surface.MCP, "progress")) == [
        FieldParityFinding(_MISSING, Surface.MCP, "progress")
    ]


@pytest.mark.parametrize(
    "reasons, exemptions",
    [
        pytest.param(JOBS_RESUME_CLI_OPTION_EXEMPTION_REASONS, JOBS_RESUME_TRANSPORT_EXEMPTIONS, id="resume"),
        pytest.param(JOBS_CANCEL_CLI_OPTION_EXEMPTION_REASONS, JOBS_CANCEL_TRANSPORT_EXEMPTIONS, id="cancel"),
    ],
)
def test_cli_option_exemptions_each_state_a_reason(reasons: dict[str, str], exemptions: dict[str, list[str]]) -> None:
    """Only the five stated options are exempt, each with a non-blank reason, and the exemption list is exactly those options."""
    assert set(reasons) == _JOBS_CONTROL_EXEMPT_OPTIONS
    assert all(reason.strip() for reason in reasons.values())
    assert exemptions == {"cli_options": list(reasons)}


@_LIVE_GROUP
def test_jobs_resume_and_cancel_surface_sets_name_the_routes_tools_and_commands() -> None:
    """Resume and cancel share the path parameter name but differ by method and path; the MCP tools return REST's ``JobResponse``."""
    for surfaces, path, method, tool, command in (
        (JOBS_RESUME_SURFACES, "/jobs/{job_id}/resume", "post", "resume_job", ("jobs", "resume")),
        (JOBS_CANCEL_SURFACES, "/jobs/{job_id}", "delete", "cancel_job", ("jobs", "cancel")),
    ):
        assert (surfaces.rest_path, surfaces.rest_method) == (path, method)
        assert surfaces.mcp_tool == tool
        assert surfaces.cli_command_path == command
        assert surfaces.mcp_response is surfaces.rest_response is JOBS_GET_SURFACES.rest_response
        assert not surfaces.is_page


# ---------------------------------------------------------------------------
# Keys (plan C9 of the keys slice, S44): create, list, revoke and rotate, one surface set and one table set per operation
# ---------------------------------------------------------------------------

_KEY_VIEW_LEAVES = ("id", "namespace", "label", "created_at", "expires_at", "status", "admin")
_KEYS_TRANSPORT_CLI = {"--json", "--api-url", "--api-key"}


@dataclass(frozen=True)
class _KeysOperation:
    """One keys operation: its tables and the live field sets the real tree must show for it."""

    surfaces: KeysFieldParitySurfaces
    request_rows: list[dict[str, Any]]
    response_rows: list[dict[str, Any]]
    exemptions: dict[str, list[str]]
    reasons: dict[str, str]
    request_fields: set[str]
    cli_fields: set[str]
    result_leaves: set[str]
    wire_leaves: set[str]


_KEYS_OPERATIONS = {
    "create": _KeysOperation(
        KEYS_CREATE_SURFACES,
        KEYS_CREATE_REQUEST_FIELD_MAPPINGS,
        KEYS_CREATE_RESPONSE_FIELD_MAPPINGS,
        KEYS_CREATE_TRANSPORT_EXEMPTIONS,
        KEYS_CREATE_CLI_OPTION_EXEMPTION_REASONS,
        request_fields={"namespace", "label", "expires_at", "admin"},
        cli_fields={"--namespace", "--label", "--expires", "--admin"} | _KEYS_TRANSPORT_CLI,
        result_leaves={f"key.{leaf}" for leaf in _KEY_VIEW_LEAVES} | {"token"},
        wire_leaves={*_KEY_VIEW_LEAVES, "token"},
    ),
    "list": _KeysOperation(
        KEYS_LIST_SURFACES,
        KEYS_LIST_REQUEST_FIELD_MAPPINGS,
        KEYS_LIST_RESPONSE_FIELD_MAPPINGS,
        KEYS_LIST_TRANSPORT_EXEMPTIONS,
        KEYS_LIST_CLI_OPTION_EXEMPTION_REASONS,
        request_fields={"status", "namespace"},
        cli_fields={"--status", "--namespace"} | _KEYS_TRANSPORT_CLI,
        result_leaves={f"keys[].{leaf}" for leaf in _KEY_VIEW_LEAVES} | {"hidden_revoked_count"},
        wire_leaves={f"keys[].{leaf}" for leaf in _KEY_VIEW_LEAVES} | {"hidden_revoked_count"},
    ),
    "revoke": _KeysOperation(
        KEYS_REVOKE_SURFACES,
        KEYS_REVOKE_REQUEST_FIELD_MAPPINGS,
        KEYS_REVOKE_RESPONSE_FIELD_MAPPINGS,
        KEYS_REVOKE_TRANSPORT_EXEMPTIONS,
        KEYS_REVOKE_CLI_OPTION_EXEMPTION_REASONS,
        request_fields={"key_id"},
        cli_fields={"key_id", "--yes"} | _KEYS_TRANSPORT_CLI,
        result_leaves={"id", "status"},
        wire_leaves={"id", "status"},
    ),
    "rotate": _KeysOperation(
        KEYS_ROTATE_SURFACES,
        KEYS_ROTATE_REQUEST_FIELD_MAPPINGS,
        KEYS_ROTATE_RESPONSE_FIELD_MAPPINGS,
        KEYS_ROTATE_TRANSPORT_EXEMPTIONS,
        KEYS_ROTATE_CLI_OPTION_EXEMPTION_REASONS,
        request_fields={"grace_seconds"},
        cli_fields={"--grace"} | _KEYS_TRANSPORT_CLI,
        result_leaves={"new_key_id", "token", "status", "old_key_id", "old_key_expires_at", "old_key_status"},
        wire_leaves={"new_key_id", "token", "status", "old_key_id", "old_key_expires_at", "old_key_status"},
    ),
}
_KEYS_OPERATION_PARAMS = [pytest.param(operation, id=name) for name, operation in _KEYS_OPERATIONS.items()]


@_LIVE_GROUP
@pytest.mark.parametrize("operation", _KEYS_OPERATION_PARAMS)
def test_keys_field_parity_on_the_real_tree(operation: _KeysOperation) -> None:
    """S44: ``admin`` ↔ ``--admin``, ``expires_at`` ↔ ``--expires``, ``grace_seconds`` ↔ ``--grace``, ``key_id`` on every surface, the response leaves across the outcome, REST and MCP; no field waiver."""
    request = collect_keys_request_fields(operation.surfaces)
    assert verify_request(operation.request_rows, request, operation.exemptions) == []
    for surface in (Surface.COMMAND, Surface.REST, Surface.MCP):
        assert request[surface] == operation.request_fields, surface
    assert request[Surface.CLI] == operation.cli_fields

    response = collect_keys_response_fields(operation.surfaces)
    assert verify_response(operation.response_rows, response) == []
    assert response[Surface.COMMAND] == operation.result_leaves
    for surface in (Surface.REST, Surface.MCP):
        assert response[surface] == operation.wire_leaves, surface
    assert {row["result_field"] for row in operation.response_rows} == operation.result_leaves
    for rows in (operation.request_rows, operation.response_rows):
        assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in rows)


@dataclass
class _SyntheticOutcome:
    id: str
    status: str


class _SyntheticResponse(BaseModel):
    id: str
    status: Literal["revoked"] = "revoked"
    note: Literal["a", "b"] = "a"


def _synthetic_keys_surfaces(*fixed: str) -> KeysFieldParitySurfaces:
    return replace(KEYS_REVOKE_SURFACES, outcome=_SyntheticOutcome, rest_response=_SyntheticResponse, fixed_response_leaves=fixed)


def test_keys_fixed_response_leaves_must_be_single_value_literals_the_outcome_lacks() -> None:
    """The synthetic twins that must fail: a fixed leaf the outcome carries (even a single-value Literal one), a leaf that is no Literal, a Literal with two values and a leaf the response lacks; the real surface sets pass."""
    for surfaces in (KEYS_REVOKE_SURFACES, KEYS_ROTATE_SURFACES):
        check_fixed_response_leaves(surfaces)
    for leaf, reason in (
        ("status", "is a field of"),
        ("id", "is a field of"),
        ("note", "not a single-value Literal"),
        ("missing", "not a top-level field"),
    ):
        with pytest.raises(ValueError, match=reason):
            check_fixed_response_leaves(_synthetic_keys_surfaces(leaf))
    with pytest.raises(ValueError, match="not a single-value Literal"):
        check_fixed_response_leaves(replace(KEYS_CREATE_SURFACES, fixed_response_leaves=("status",)))


def _live_from_rows(operation: _KeysOperation) -> LiveFields:
    """The live request fields a surface set would show when it carries exactly what the table maps (plus the exempt CLI options)."""
    rows = operation.request_rows
    return {
        Surface.COMMAND: frozenset(row["command_field"] for row in rows),
        Surface.REST: frozenset(row["rest_field"] for row in rows),
        Surface.MCP: frozenset(row["mcp_param"] for row in rows),
        Surface.CLI: frozenset(row["cli_option"] for row in rows) | frozenset(operation.exemptions["cli_options"]),
    }


@pytest.mark.parametrize("operation", _KEYS_OPERATION_PARAMS)
def test_field_parity_flags_a_missing_cli_option_for_keys(operation: _KeysOperation) -> None:
    """The synthetic twin that must fail: a table-shaped live set passes, and dropping any mapped CLI option or REST or MCP field (named by its command field), or adding an unmapped one, is reported."""
    live = _live_from_rows(operation)
    assert verify_request(operation.request_rows, live, operation.exemptions) == []
    for row in operation.request_rows:
        assert verify_request(operation.request_rows, _without(live, Surface.CLI, row["cli_option"]), operation.exemptions) == [
            FieldParityFinding(_MISSING, Surface.CLI, row["command_field"])
        ]
        assert verify_request(operation.request_rows, _without(live, Surface.REST, row["rest_field"]), operation.exemptions) == [
            FieldParityFinding(_MISSING, Surface.REST, row["command_field"])
        ]
        assert verify_request(operation.request_rows, _without(live, Surface.MCP, row["mcp_param"]), operation.exemptions) == [
            FieldParityFinding(_MISSING, Surface.MCP, row["command_field"])
        ]
    assert verify_request(operation.request_rows, _with(live, Surface.CLI, "--extra"), operation.exemptions) == [
        FieldParityFinding(_UNMAPPED, Surface.CLI, "--extra")
    ]
    assert verify_request(operation.request_rows, _with(live, Surface.COMMAND, "extra"), operation.exemptions) == [
        FieldParityFinding(_UNMAPPED, Surface.COMMAND, "extra")
    ]


def test_field_parity_flags_each_keys_cli_option_that_is_no_longer_exempt() -> None:
    """Dropping an exemption names that option (the exemption list is what lets ``--yes`` and the transport options pass)."""
    for operation in _KEYS_OPERATIONS.values():
        live = _live_from_rows(operation)
        for option in operation.exemptions["cli_options"]:
            remaining = {"cli_options": [other for other in operation.exemptions["cli_options"] if other != option]}
            assert verify_request(operation.request_rows, live, remaining) == [FieldParityFinding(_UNMAPPED, Surface.CLI, option)]


@_LIVE_GROUP
@pytest.mark.parametrize("operation", _KEYS_OPERATION_PARAMS)
def test_cli_option_exemptions_for_keys_each_state_a_reason(operation: _KeysOperation) -> None:
    """Each exempt CLI option states a non-blank reason and is a live option of the real command (a stale exemption names an option the CLI no longer has)."""
    assert all(reason.strip() for reason in operation.reasons.values())
    assert set(operation.reasons) <= collect_keys_request_fields(operation.surfaces)[Surface.CLI]


# ---------------------------------------------------------------------------
# Collection list (S8)
# ---------------------------------------------------------------------------

_COLLECTION_ENTRY_FIELDS = frozenset(
    {
        "name",
        "path",
        "namespace",
        "description",
        "description_source",
        "description_status",
        "doc_count",
        "chunk_count",
        "status",
        "searchable",
        "active_embedding_model",
        "pending_embedding_model",
        "needs_reindex",
        "last_indexed",
        "last_described",
    }
)


def test_listFields_matchAcrossRestMcp() -> None:
    """S1: every entry field is claimed on REST and MCP with no waiver, and a field lost or added on one surface is reported."""
    live = collect_collections_list_response_fields(COLLECTIONS_LIST_SURFACES)
    rows = COLLECTIONS_LIST_RESPONSE_FIELD_MAPPINGS

    assert verify_response(rows, live) == []
    assert live == {surface: _COLLECTION_ENTRY_FIELDS for surface in (Surface.COMMAND, Surface.REST, Surface.MCP)}
    assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in rows)
    for surface in (Surface.REST, Surface.MCP):
        assert verify_response(rows, _without(live, surface, "searchable")) == [
            FieldParityFinding(_MISSING, surface, "searchable")
        ]
        assert verify_response(rows, _with(live, surface, "embedding_model")) == [
            FieldParityFinding(_UNMAPPED, surface, "embedding_model")
        ]
    assert verify_response(rows, _with(live, Surface.COMMAND, "extra")) == [
        FieldParityFinding(_UNMAPPED, Surface.COMMAND, "extra")
    ]


def test_listFields_mcpColumn_readsTheRealToolAnswer(monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: a tool that answers another shape than REST's entry is reported, since the MCP column is what the tool answers."""

    class _Drifted(BaseModel):
        name: str
        embedding_model: str

    monkeypatch.setattr(mcp_module, "render_collection_summary", lambda record: _Drifted(name=record.name, embedding_model=""))

    findings = verify_response(
        COLLECTIONS_LIST_RESPONSE_FIELD_MAPPINGS, collect_collections_list_response_fields(COLLECTIONS_LIST_SURFACES)
    )

    assert FieldParityFinding(_UNMAPPED, Surface.MCP, "embedding_model") in findings
    assert FieldParityFinding(_MISSING, Surface.MCP, "searchable") in findings


# ---------------------------------------------------------------------------
# Collection detail (S9)
# ---------------------------------------------------------------------------

_COLLECTION_DETAIL_FIELDS = _COLLECTION_ENTRY_FIELDS | {
    "reindex_job_id",
    "centroid_present",
    "acl_protected_count",
    "acl_open_count",
    "default_ttl_seconds",
    "schema_version",
}


def test_detailFields_matchAcrossRestMcp() -> None:
    """S1: every detail field is claimed on REST and MCP with no waiver, and a field lost or added on one surface is reported."""
    live = collect_collection_detail_response_fields(COLLECTION_DETAIL_SURFACES)
    rows = COLLECTION_DETAIL_RESPONSE_FIELD_MAPPINGS

    assert verify_response(rows, live) == []
    assert live == {surface: _COLLECTION_DETAIL_FIELDS for surface in (Surface.COMMAND, Surface.REST, Surface.MCP)}
    assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in rows)
    for surface in (Surface.REST, Surface.MCP):
        assert verify_response(rows, _without(live, surface, "acl_open_count")) == [
            FieldParityFinding(_MISSING, surface, "acl_open_count")
        ]
        assert verify_response(rows, _with(live, surface, "embedding_model")) == [
            FieldParityFinding(_UNMAPPED, surface, "embedding_model")
        ]


def test_detailFields_mcpColumn_readsTheRealToolAnswer(monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: a tool that answers another shape than REST's detail is reported, since the MCP column is what the tool answers."""

    class _Drifted(BaseModel):
        name: str
        embedding_model: str

    monkeypatch.setattr(mcp_module, "render_collection_detail", lambda record: _Drifted(name=record.name, embedding_model=""))

    findings = verify_response(
        COLLECTION_DETAIL_RESPONSE_FIELD_MAPPINGS, collect_collection_detail_response_fields(COLLECTION_DETAIL_SURFACES)
    )

    assert FieldParityFinding(_UNMAPPED, Surface.MCP, "embedding_model") in findings
    assert FieldParityFinding(_MISSING, Surface.MCP, "schema_version") in findings


def test_collectionUpdateFields_matchAcrossInterfaces() -> None:
    """C2, C4, C5: REST, MCP and the CLI carry the same request fields of the update; REST and MCP the detail's response fields."""
    rows = COLLECTION_UPDATE_REQUEST_FIELD_MAPPINGS
    request = collect_collection_update_request_fields(COLLECTION_UPDATE_SURFACES)
    response = collect_collection_update_response_fields(COLLECTION_UPDATE_SURFACES)

    assert verify_request(rows, request, COLLECTION_UPDATE_TRANSPORT_EXEMPTIONS) == []
    assert response == {surface: _COLLECTION_DETAIL_FIELDS for surface in (Surface.COMMAND, Surface.REST, Surface.MCP)}
    assert verify_response(COLLECTION_DETAIL_RESPONSE_FIELD_MAPPINGS, response) == []
    assert not any({"waived_surfaces", "waiver_reason"} & row.keys() for row in rows)
    # The CLI needs both expiry options: one alone cannot say "set" and "remove".
    for option in ("--default-ttl", "--no-default-ttl"):
        assert verify_request(rows, _without(request, Surface.CLI, option), COLLECTION_UPDATE_TRANSPORT_EXEMPTIONS) == [
            FieldParityFinding(_MISSING, Surface.CLI, "default_ttl_seconds")
        ]


def test_ingestFields_matchAcrossInterfaces() -> None:
    """C1: REST, the three MCP tools and the CLI carry the ingest command; REST and MCP report the same items."""
    rows = INGEST_REQUEST_FIELD_MAPPINGS
    request = collect_ingest_request_fields(INGEST_SURFACES)
    response = collect_ingest_response_fields(INGEST_SURFACES)

    assert verify_request(rows, request, INGEST_TRANSPORT_EXEMPTIONS) == []
    assert verify_response(INGEST_RESPONSE_FIELD_MAPPINGS, response) == []
    exempt = set(INGEST_TRANSPORT_EXEMPTIONS["cli_options"])
    assert exempt == {"--wait", "--api-url", "--api-key"}
    assert exempt <= request[Surface.CLI]
    # The union above would hide a field one tool lost, so each tool is held to its own set.
    every_mcp_field = {row["mcp_param"] for row in rows if "mcp_param" in row}
    for tool in INGEST_SURFACES.mcp_tools:
        assert collect_ingest_mcp_tool_fields(INGEST_SURFACES, tool) == every_mcp_field - {
            name for name in every_mcp_field if name.startswith(INGEST_MCP_TOOL_OMISSIONS[tool])
        }
    assert verify_request(rows, _without(request, Surface.CLI, "--scope"), INGEST_TRANSPORT_EXEMPTIONS) == [
        FieldParityFinding(_MISSING, Surface.CLI, "chunk_scopes")
    ]


def test_documentsListFields_matchAcrossInterfaces() -> None:
    """S2: REST, MCP and the CLI carry the same request fields of the document list; REST and MCP the same response fields."""
    request = verify_request(
        DOCUMENTS_LIST_REQUEST_FIELD_MAPPINGS,
        collect_documents_request_fields(DOCUMENTS_LIST_SURFACES),
        DOCUMENTS_LIST_TRANSPORT_EXEMPTIONS,
    )
    response = verify_response(
        DOCUMENTS_LIST_RESPONSE_FIELD_MAPPINGS, collect_documents_response_fields(DOCUMENTS_LIST_SURFACES)
    )

    assert request == []
    assert response == []


def test_documentExpiringFields_matchAcrossInterfaces() -> None:
    """C3, C4, C5: REST, MCP and the CLI carry the same request fields of the expiring list; REST and MCP the same response fields."""
    request = verify_request(
        DOCUMENTS_EXPIRING_REQUEST_FIELD_MAPPINGS,
        collect_documents_request_fields(DOCUMENTS_EXPIRING_SURFACES),
        DOCUMENTS_EXPIRING_TRANSPORT_EXEMPTIONS,
    )
    live_response = collect_documents_response_fields(DOCUMENTS_EXPIRING_SURFACES)

    assert request == []
    assert verify_response(DOCUMENTS_EXPIRING_RESPONSE_FIELD_MAPPINGS, live_response) == []
    assert verify_response(
        DOCUMENTS_EXPIRING_RESPONSE_FIELD_MAPPINGS, _without(live_response, Surface.MCP, "items[].overdue")
    ) == [FieldParityFinding(_MISSING, Surface.MCP, "items[].overdue")]


def test_collectionAddFields_matchAcrossInterfaces() -> None:
    """C5: REST, MCP and the CLI carry the same request fields of a collection add; REST and MCP answer the same job."""
    request = verify_request(
        COLLECTION_ADD_REQUEST_FIELD_MAPPINGS,
        collect_collection_add_request_fields(COLLECTION_ADD_SURFACES),
        COLLECTION_ADD_TRANSPORT_EXEMPTIONS,
    )
    response = verify_response(
        COLLECTION_ADD_RESPONSE_FIELD_MAPPINGS, collect_collection_add_response_fields(COLLECTION_ADD_SURFACES)
    )

    assert request == []
    assert response == []


def test_metadataReindexFields_matchAcrossInterfaces() -> None:
    """C5: REST, MCP and the CLI carry the same request fields of a metadata reindex; REST and MCP answer the same job."""
    request = verify_request(
        METADATA_REINDEX_REQUEST_FIELD_MAPPINGS,
        collect_reindex_request_fields(METADATA_REINDEX_SURFACES),
        METADATA_REINDEX_TRANSPORT_EXEMPTIONS,
    )
    response = verify_response(
        METADATA_REINDEX_RESPONSE_FIELD_MAPPINGS, collect_reindex_response_fields(METADATA_REINDEX_SURFACES)
    )

    assert request == []
    assert response == []


def test_reindexFields_matchAcrossInterfaces() -> None:
    """C5: REST, MCP and the CLI carry the same request field of a reindex; REST and MCP answer the same job."""
    request = verify_request(
        REINDEX_REQUEST_FIELD_MAPPINGS, collect_reindex_request_fields(REINDEX_SURFACES), REINDEX_TRANSPORT_EXEMPTIONS
    )
    response = verify_response(REINDEX_RESPONSE_FIELD_MAPPINGS, collect_reindex_response_fields(REINDEX_SURFACES))

    assert request == []
    assert response == []


def test_collectionDeleteFields_matchAcrossInterfaces() -> None:
    """C5: REST, MCP and the CLI carry the same request field of a collection delete; REST and MCP the same response fields."""
    request = verify_request(
        COLLECTION_DELETE_REQUEST_FIELD_MAPPINGS,
        collect_documents_request_fields(COLLECTION_DELETE_SURFACES),
        COLLECTION_DELETE_TRANSPORT_EXEMPTIONS,
    )
    response = verify_response(
        COLLECTION_DELETE_RESPONSE_FIELD_MAPPINGS, collect_documents_response_fields(COLLECTION_DELETE_SURFACES)
    )

    assert request == []
    assert response == []


def test_documentDeleteFields_matchAcrossInterfaces() -> None:
    """C3, C4, C5: REST, MCP and the CLI carry the same request fields of a document delete; REST and MCP the same response fields."""
    request = verify_request(
        DOCUMENTS_DELETE_REQUEST_FIELD_MAPPINGS,
        collect_documents_request_fields(DOCUMENTS_DELETE_SURFACES),
        DOCUMENTS_DELETE_TRANSPORT_EXEMPTIONS,
    )
    response = verify_response(
        DOCUMENTS_DELETE_RESPONSE_FIELD_MAPPINGS, collect_documents_response_fields(DOCUMENTS_DELETE_SURFACES)
    )

    assert request == []
    assert response == []
