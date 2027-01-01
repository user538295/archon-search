"""The field-level parity check (plan C9, brief Q3): the fields each interface carries, against an explicit mapping.

:func:`verify_request` compares a search flavour's command fields with the REST request model, the MCP tool's input schema
and the Click command's parameters; :func:`verify_response` compares the service outcome's fields with the REST and MCP
response models (the CLI's ``--json`` prints the REST body, so the CLI has no response surface). Both return the
:class:`FieldParityFinding` list; an empty list means parity holds. The collectors (:func:`collect_request_fields`,
:func:`collect_response_fields`) read the live schemas of one :class:`FieldParitySurfaces` set (``SEARCH_SURFACES``,
``SEARCH_WITH_CONTEXT_SURFACES``, ``EXPLAIN_SURFACES``, ``ROUTE_SURFACES``). The contracts are
``Documentation/Backlog/interface-parity/01_search-c9-field-parity.tsp``,
``tsp_contract/02_search_with_context-c10-field-parity.tsp`` and ``tsp_contract/03_explain-c10-field-parity.tsp`` and ``tsp_contract/04_route-c10-field-parity.tsp``; the jobs slice (``tsp_contract/05_jobs_get_and_list-c9-field-parity.tsp``; REST request fields are the live OpenAPI parameters) adds :class:`JobsFieldParitySurfaces` (one set per operation: list, get, and, from ``tsp_contract/06_job_resume_and_cancel-c9-field-parity.tsp``, resume and cancel) with
:func:`collect_jobs_request_fields` and :func:`collect_jobs_response_fields`; the keys slice
(``tsp_contract/07_keys-c9-field-parity.tsp``) adds :class:`KeysFieldParitySurfaces` (one set per operation: create, list, revoke,
rotate) with :func:`collect_keys_request_fields` and :func:`collect_keys_response_fields`; the mapping
data is ``field_registry.py``. The collection list (``tsp_contract/08_list_collections-c2-collection-entry.tsp``) is response
only: :class:`CollectionFieldSurfaces` with :func:`collect_collections_list_response_fields`; the collection detail
(roadmap S9) too, with :func:`collect_collection_detail_response_fields`. The collection update (roadmap S13,
``tsp_contract/13_patch_collection-c2-rest-patch-collection.tsp``, ``-c4-mcp-update-collection-tool.tsp`` and
``-c5-cli-collection-update.tsp``) has request and response fields: :class:`CollectionUpdateSurfaces` with
:func:`collect_collection_update_request_fields` and :func:`collect_collection_update_response_fields`. Ingest (roadmap S16) has request and response fields over three MCP tools: :class:`IngestSurfaces` with
:func:`collect_ingest_request_fields` and :func:`collect_ingest_response_fields`. The document list (roadmap S10) has request and response
fields: :class:`DocumentsFieldParitySurfaces` with :func:`collect_documents_request_fields` and
:func:`collect_documents_response_fields`; the document delete (roadmap S11,
``tsp_contract/11_delete_document-c3-rest-delete-document.tsp``, ``-c4-mcp-delete-document.tsp`` and
``-c5-cli-document-delete.tsp``) and the expiring list (roadmap S12, ``tsp_contract/12_expiring_chunks-c3-rest-expiring.tsp``,
``-c4-mcp-list-expiring-documents-tool.tsp`` and ``-c5-cli-document-expiring.tsp``) use the same surface set type, as does the collection delete (roadmap S14,
``tsp_contract/14_delete_add_collection-c5-mcp-add-delete-tools.tsp``). The collection add (roadmap S15, same contract)
has its own surface set (:data:`COLLECTION_ADD_SURFACES`): REST takes a body model, the answer is the job every surface renders.

Field names. A field is a leaf of its model, named by its dotted path: the nested ``filters`` of the command and of REST's
request give ``filters.file_type``, a list of models adds ``[]`` (``results[].doc_id``, ``excluded_collections[].name``), MCP
and the CLI are flat (``file_type``, ``--file-type``). A CLI option is its longest-form flag (``--top-k``) and the positional
argument is its bare name (``query``). :data:`Surface.COMMAND` stands for the source side: the command for a request, the
service result for a response.

Mapping shape. A mapping is a plain dict (so a test can copy and mutate it), one per source field::

    {"command_field": "top_k", "rest_field": "top_k", "mcp_param": "top_k", "cli_option": "--top-k"}
    {"result_field": "include_metadata", "rest_field": ..., "mcp_field": ...,
     "waived_surfaces": ["rest", "mcp"], "waiver_reason": "why"}

``None`` or an absent name means the surface does not carry the field, which needs a waiver naming that surface. A name may be a
list when one source leaf feeds several wire fields (explain's ``score`` is derived from the breakdown): the surface carries the
field only when it carries every name, and each name of the list counts as mapped. Any waiver key
makes the row a waiver; it is invalid, and covers nothing, without a surface list or without a non-blank reason, and one
surface it names is invalid when it is not a checked surface (``command``; ``cli`` on a response) or when it does carry the field.

Three failure kinds (:class:`FieldParityFailure`): a source field a surface does not carry and no waiver covers, or a
mapping row for a source field that no longer exists (``missing_on_surface``); a surface field no mapping names, or a source
field with no mapping row, bar the CLI transport options of the exemption set (``unmapped_surface_field``); an invalid waiver
(``invalid_waiver``). An unknown surface or key, a missing source key or a second row for one source field is a malformed
mapping and raises :class:`ValueError`, as does a model field with an alias or one that holds two models (its dotted name would
be wrong or ambiguous). Values are not compared: a name is either carried or not, and no contract failure kind names a value difference.
"""
from __future__ import annotations

import asyncio
import functools
import os
import secrets
import tempfile
import types
import typing
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import click
from pydantic import BaseModel

from archon_search._types import DocumentInfo, ExpiringDocumentInfo
from archon_search.cli.main import main as cli_main
from archon_search.config import SearchConfig
from archon_search.jobs.model import job_to_dict
from archon_search.jobs.store import JobStore
from archon_search.key_manager import KeyStore
from archon_search.server import mcp as mcp_module
from archon_search.server.app import create_app
from archon_search.server.mcp_schemas import (
    IngestResultSchema,
    McpSearchResponse,
    McpSearchWithContextResponse,
)
from archon_search.server.routes_collections import (
    AddCollectionRequest,
    ReindexMetadataRequest,
)
from archon_search.server.routes_jobs import IngestRequest
from archon_search.server.routes_search import SearchRequest, SearchResponse
from archon_search.server.routes_search_with_context import (
    SearchWithContextRequest,
    SearchWithContextResponse,
)
from archon_search.server.schemas import (
    CollectionDetail,
    CollectionSummary,
    DeleteResponse,
    DocumentDeleteResponse,
    DocumentListResponse,
    ExpiringDocumentsResponse,
    ExplainRequest,
    ExplainResponse,
    JobListResponse,
    JobResponse,
    KeyCreateRequest,
    KeyCreateResponse,
    KeyListResponse,
    KeyRevokeResponse,
    KeyRotateRequest,
    KeyRotateResponse,
    PatchCollectionBody,
    RouteRequest,
    RouteResponse,
)
from archon_search.services import ingest_job
from archon_search.services.authz import AuthIdentity
from archon_search.services.collection_registry_service import (
    CollectionAddCommand,
    CollectionDeleteCommand,
    CollectionDeleteOutcome,
)
from archon_search.services.collection_runtime import JobIngest
from archon_search.services.collections_service import (
    CollectionCounts,
    CollectionDetailRecord,
    CollectionRecord,
    CollectionsListOutcome,
    CollectionUpdateCommand,
    build_collection_record,
)
from archon_search.services.documents_service import (
    DocumentsDeleteCommand,
    DocumentsDeleteOutcome,
    DocumentsExpiringCommand,
    DocumentsExpiringOutcome,
    DocumentsListCommand,
    DocumentsListOutcome,
)
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import ExplainOutcome
from archon_search.services.ingest_command import (
    IngestCommand,
    IngestDocument,
    ItemResult,
    ResolvedIngest,
)
from archon_search.services.jobs_command import (
    JobsCancelCommand,
    JobsGetCommand,
    JobsListCommand,
    JobsResumeCommand,
)
from archon_search.services.jobs_service import JobsListOutcome
from archon_search.services.keys_command import (
    KeysCreateCommand,
    KeysCreateOutcome,
    KeysListCommand,
    KeysListOutcome,
    KeysRevokeCommand,
    KeysRevokeOutcome,
    KeysRotateCommand,
    KeysRotateOutcome,
)
from archon_search.services.reindex_service import (
    MetadataReindexCommand,
    ReindexCommand,
)
from archon_search.services.route_command import RouteCommand
from archon_search.services.route_service import RouteOutcome
from archon_search.services.search_command import (
    SearchCommand,
    SearchWithContextCommand,
)
from archon_search.services.search_service import (
    SearchOutcome,
    SearchWithContextOutcome,
)
from archon_search.types import IngestJob, JobStatus
from tests._mcp_tools import input_properties, registered_tools

_SEQUENCE_PATH_MARK = "[]"


@dataclass(frozen=True)
class FieldParitySurfaces:
    """The live types and names of one search flavour: what each surface is read from."""

    command: type
    outcome: type
    rest_request: type
    rest_response: type
    mcp_tool: str
    mcp_response: type
    cli_command: str


SEARCH_SURFACES = FieldParitySurfaces(
    command=SearchCommand,
    outcome=SearchOutcome,
    rest_request=SearchRequest,
    rest_response=SearchResponse,
    mcp_tool="search",
    mcp_response=McpSearchResponse,
    cli_command="search",
)
SEARCH_WITH_CONTEXT_SURFACES = FieldParitySurfaces(
    command=SearchWithContextCommand,
    outcome=SearchWithContextOutcome,
    rest_request=SearchWithContextRequest,
    rest_response=SearchWithContextResponse,
    mcp_tool="search_with_context",
    mcp_response=McpSearchWithContextResponse,
    cli_command="search-with-context",
)
# The MCP ``explain`` tool returns REST's ``ExplainResponse`` (plan Q2), so its response column reads the same model.
EXPLAIN_SURFACES = FieldParitySurfaces(
    command=ExplainCommand,
    outcome=ExplainOutcome,
    rest_request=ExplainRequest,
    rest_response=ExplainResponse,
    mcp_tool="explain",
    mcp_response=ExplainResponse,
    cli_command="explain",
)
# The MCP ``route`` tool returns REST's ``RouteResponse`` (plan Q5), so its response column reads the same model.
ROUTE_SURFACES = FieldParitySurfaces(
    command=RouteCommand,
    outcome=RouteOutcome,
    rest_request=RouteRequest,
    rest_response=RouteResponse,
    mcp_tool="route",
    mcp_response=RouteResponse,
    cli_command="route",
)


class Surface(StrEnum):
    COMMAND = "command"
    REST = "rest"
    MCP = "mcp"
    CLI = "cli"


class FieldParityFailure(StrEnum):
    MISSING_ON_SURFACE = "missing_on_surface"
    UNMAPPED_SURFACE_FIELD = "unmapped_surface_field"
    INVALID_WAIVER = "invalid_waiver"


@dataclass(frozen=True)
class FieldParityFinding:
    failure: FieldParityFailure
    surface: Surface
    field: str


LiveFields = Mapping[Surface, frozenset[str]]
"""The field names each surface carries now, keyed by surface (``COMMAND`` is the source side)."""

_REQUEST_SURFACES = (Surface.REST, Surface.MCP, Surface.CLI)
_RESPONSE_SURFACES = (Surface.REST, Surface.MCP)

_COMMON_KEYS = frozenset({"waived_surfaces", "waiver_reason"})
_REQUEST_KEYS = {
    "command_field": None,
    "rest_field": Surface.REST,
    "mcp_param": Surface.MCP,
    "cli_option": Surface.CLI,
}
_RESPONSE_KEYS = {"result_field": None, "rest_field": Surface.REST, "mcp_field": Surface.MCP}


@dataclass(frozen=True)
class _Mapping:
    source: str
    names: Mapping[Surface, tuple[str, ...]]
    has_waiver: bool
    waived_surfaces: tuple[Surface, ...]
    waiver_reason: str | None

    @property
    def waiver_reason_is_blank(self) -> bool:
        return not (self.waiver_reason or "").strip()


def _parsed_mappings(rows: Sequence[Mapping[str, Any]], keys: Mapping[str, Surface | None]) -> list[_Mapping]:
    source_key = next(key for key, surface in keys.items() if surface is None)
    parsed: list[_Mapping] = []
    for row in rows:
        unknown = set(row) - keys.keys() - _COMMON_KEYS
        if unknown:
            raise ValueError(f"unknown key {sorted(unknown)} in a field mapping")
        if source_key not in row:
            raise ValueError(f"missing key {source_key!r} in a field mapping")
        if any(mapping.source == row[source_key] for mapping in parsed):
            raise ValueError(f"duplicate mapping for {row[source_key]!r}")
        parsed.append(
            _Mapping(
                source=row[source_key],
                names={surface: _parsed_names(row.get(key)) for key, surface in keys.items() if surface is not None},
                has_waiver=not _COMMON_KEYS.isdisjoint(row),
                waived_surfaces=tuple(_parsed_surface(value) for value in row.get("waived_surfaces") or ()),
                waiver_reason=row.get("waiver_reason"),
            )
        )
    return parsed


def _parsed_names(value: str | Sequence[str] | None) -> tuple[str, ...]:
    """The wire names of one surface in a row: none, one name, or the list of names one source leaf feeds."""
    if value is None:
        return ()
    return (value,) if isinstance(value, str) else tuple(value)


def _parsed_surface(value: object) -> Surface:
    try:
        return Surface(value)
    except ValueError:
        raise ValueError(f"unknown surface {value!r} in a field mapping") from None


def _carries(mapping: _Mapping, surface: Surface, live: LiveFields) -> bool:
    names = mapping.names[surface]
    return bool(names) and all(name in live[surface] for name in names)


def _checked_waiver(
    mapping: _Mapping, live: LiveFields, checked: Sequence[Surface]
) -> tuple[list[FieldParityFinding], frozenset[Surface]]:
    """The invalid-waiver findings of one mapping and the surfaces its waiver validly covers."""
    if not mapping.has_waiver:
        return [], frozenset()
    findings: list[FieldParityFinding] = []
    if not mapping.waived_surfaces or mapping.waiver_reason_is_blank:
        findings.append(FieldParityFinding(FieldParityFailure.INVALID_WAIVER, Surface.COMMAND, mapping.source))
    covered = set()
    for surface in mapping.waived_surfaces:
        if surface not in checked or _carries(mapping, surface, live):
            findings.append(FieldParityFinding(FieldParityFailure.INVALID_WAIVER, surface, mapping.source))
        else:
            covered.add(surface)
    unique = list(dict.fromkeys(findings))
    return unique, frozenset() if mapping.waiver_reason_is_blank else frozenset(covered)


def _verify(
    mappings: Sequence[_Mapping],
    live: LiveFields,
    checked: Sequence[Surface],
    exempt: Mapping[Surface, Collection[str]],
) -> list[FieldParityFinding]:
    findings = [
        FieldParityFinding(FieldParityFailure.UNMAPPED_SURFACE_FIELD, Surface.COMMAND, name)
        for name in sorted(live[Surface.COMMAND] - {mapping.source for mapping in mappings})
    ]
    for mapping in mappings:
        if mapping.source not in live[Surface.COMMAND]:
            findings.append(FieldParityFinding(FieldParityFailure.MISSING_ON_SURFACE, Surface.COMMAND, mapping.source))
        waiver_findings, covered = _checked_waiver(mapping, live, checked)
        findings += waiver_findings
        findings += [
            FieldParityFinding(FieldParityFailure.MISSING_ON_SURFACE, surface, mapping.source)
            for surface in checked
            if surface not in covered and not _carries(mapping, surface, live)
        ]
    for surface in checked:
        mapped = {name for mapping in mappings for name in mapping.names[surface]}
        findings += [
            FieldParityFinding(FieldParityFailure.UNMAPPED_SURFACE_FIELD, surface, name)
            for name in sorted(live[surface] - mapped - set(exempt.get(surface, ())))
        ]
    return findings


def verify_request(
    mappings: Sequence[Mapping[str, Any]], live: LiveFields, exemptions: Mapping[str, Collection[str]]
) -> list[FieldParityFinding]:
    """Compare the command-field mappings with the live command, REST, MCP and CLI fields.

    *exemptions* lists the CLI ``cli_options`` that carry no command field (the transport options); they are the only
    surface fields allowed to map to nothing.
    """
    exempt = {Surface.CLI: frozenset(exemptions.get("cli_options", ()))}
    return _verify(_parsed_mappings(mappings, _REQUEST_KEYS), live, _REQUEST_SURFACES, exempt)


def verify_response(mappings: Sequence[Mapping[str, Any]], live: LiveFields) -> list[FieldParityFinding]:
    """Compare the result-field mappings with the live service result, REST response and MCP response fields."""
    return _verify(_parsed_mappings(mappings, _RESPONSE_KEYS), live, _RESPONSE_SURFACES, {})


# ---------------------------------------------------------------------------
# Collectors: the live schemas
# ---------------------------------------------------------------------------


def _fields_of(model: type) -> dict[str, Any]:
    """Field name to annotation of a Pydantic model or a dataclass; a field with an alias is refused (its wire name differs)."""
    if issubclass(model, BaseModel):
        for name, field in model.model_fields.items():
            if field.alias or field.validation_alias or field.serialization_alias:
                raise ValueError(f"{model.__name__}.{name} has an alias, so its attribute name is not its wire name")
        return {name: field.annotation for name, field in model.model_fields.items()}
    hints = typing.get_type_hints(model)
    return {field.name: hints[field.name] for field in fields(model)}


def _nested_model(annotation: object) -> tuple[type | None, bool]:
    """The model or dataclass an annotation holds, directly or inside an optional or a sequence, and whether it is a sequence."""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType, list, tuple):
        is_sequence = origin in (list, tuple)
        found = []
        for argument in typing.get_args(annotation):
            if argument is Ellipsis or argument is type(None):
                continue
            model, nested_sequence = _nested_model(argument)
            if model is not None:
                found.append((model, is_sequence or nested_sequence))
        if len(found) > 1:
            raise ValueError(f"{annotation!r} holds more than one model, so its leaf names are ambiguous")
        return found[0] if found else (None, False)
    if isinstance(annotation, type) and (is_dataclass(annotation) or issubclass(annotation, BaseModel)):
        return annotation, False
    return None, False


def leaf_names(model: type, prefix: str = "") -> frozenset[str]:
    """The dotted leaf field names of a Pydantic model or dataclass (a list of models adds ``[]``)."""
    names: set[str] = set()
    for name, annotation in _fields_of(model).items():
        nested, is_sequence = _nested_model(annotation)
        if nested is None:
            names.add(f"{prefix}{name}")
        else:
            mark = _SEQUENCE_PATH_MARK if is_sequence else ""
            names |= leaf_names(nested, f"{prefix}{name}{mark}.") or {f"{prefix}{name}"}
    return frozenset(names)


def _mcp_tool_params(tool_name: str) -> frozenset[str]:
    """The input properties the real FastMCP advertises for one tool."""
    tool = registered_tools(MagicMock(spec=KeyStore))[tool_name]
    return frozenset(input_properties(tool))


def _click_parameter_names(command: click.Command) -> frozenset[str]:
    """One Click command's options by their longest ``--`` flag, and its arguments by name."""
    names = set()
    for parameter in command.params:
        if isinstance(parameter, click.Option):
            names.add(max((flag for flag in parameter.opts if flag.startswith("--")), key=len, default=parameter.opts[0]))
        else:
            names.add(parameter.name)
    return frozenset(names)


def _cli_command_fields(command_name: str) -> frozenset[str]:
    """One top-level CLI command's options by their longest ``--`` flag, and its arguments by name."""
    return _cli_nested_command_fields((command_name,))


def _cli_nested_command_fields(command_path: Sequence[str]) -> frozenset[str]:
    """The parameters of a command reached through groups (``("jobs", "list")``), read as :func:`_cli_command_fields` reads one."""
    command: click.Command = cli_main
    context = click.Context(cli_main, info_name=cli_main.name)
    for name in command_path:
        if not isinstance(command, click.Group):
            raise LookupError(f"the CLI command {command.name!r} is not a group, so it has no {name!r} subcommand")  # noqa: TRY004 — a missing subcommand path is a lookup failure (LookupError), as the pinned tests expect
        child = command.get_command(context, name)
        if child is None:
            raise LookupError(f"the CLI has no {' '.join(command_path)!r} command")
        command = child
        context = click.Context(command, parent=context, info_name=name)
    return _click_parameter_names(command)


@dataclass(frozen=True)
class CollectionFieldSurfaces:
    """The live types and names of one collection entry or detail, response only: neither has request fields to compare
    and the CLI prints the REST body."""

    record: type
    rest_response: type
    mcp_tool: str


COLLECTIONS_LIST_SURFACES = CollectionFieldSurfaces(
    record=CollectionRecord,
    rest_response=CollectionSummary,
    mcp_tool="list_collections",
)


COLLECTION_DETAIL_SURFACES = CollectionFieldSurfaces(
    record=CollectionDetailRecord,
    rest_response=CollectionDetail,
    mcp_tool="get_collection_meta",
)


def _stand_in_record() -> CollectionRecord:
    return build_collection_record(
        "c", path="", meta=None, counts=CollectionCounts(), recorded=None, config=None, overlay=None
    )


def _mcp_answer(factory: str, tool_name: str, service: MagicMock, arguments: dict[str, Any]) -> Any:
    """What the real MCP tool answers over the stand-in *service* its *factory* builds.

    These tools declare plain dicts, so there is no response model to read: what they render is the wire.
    """
    identity = AuthIdentity(namespace="default", admin=False)
    with (
        patch.object(mcp_module, factory, return_value=service),
        patch.object(mcp_module, "_get_request_identity", return_value=identity),
    ):
        # The write tools track their task on the app state.
        app = mcp_module.create_app(MagicMock(), app_state=MagicMock())
        return asyncio.run(app.call_tool(tool_name, arguments)).structured_content


def _mcp_list_entry_fields(tool_name: str) -> frozenset[str]:
    """The keys of the entry the real MCP list tool answers, over a service that lists one collection."""
    service = MagicMock()
    service.list = AsyncMock(return_value=CollectionsListOutcome(items=(_stand_in_record(),)))
    (entry,) = _mcp_answer("build_collections_service", tool_name, service, {})["result"]
    return frozenset(entry)


def _mcp_detail_fields(tool_name: str, method: str, arguments: dict[str, Any]) -> frozenset[str]:
    """The keys the real MCP tool answers, over a service whose *method* gives one collection's detail."""
    record = _stand_in_record()
    detail = CollectionDetailRecord(
        **{field.name: getattr(record, field.name) for field in fields(record)},
        reindex_job_id=None,
        centroid_present=False,
        acl_protected_count=0,
        acl_open_count=0,
        default_ttl_seconds=None,
        schema_version=0,
    )
    service = MagicMock()
    setattr(service, method, AsyncMock(return_value=detail))
    return frozenset(_mcp_answer("build_collections_service", tool_name, service, arguments))


def collect_collections_list_response_fields(surfaces: CollectionFieldSurfaces) -> LiveFields:
    """The live entry fields: the service record, REST's response model and the entry the MCP tool answers.

    The record is flat and its annotations name types imported for type checking only, so its field names are read
    without resolving them.
    """
    return {
        Surface.COMMAND: frozenset(field.name for field in fields(surfaces.record)),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: _mcp_list_entry_fields(surfaces.mcp_tool),
    }


def collect_collection_detail_response_fields(surfaces: CollectionFieldSurfaces) -> LiveFields:
    """The live detail fields: the service record, REST's response model and what the MCP tool answers."""
    return {
        Surface.COMMAND: frozenset(field.name for field in fields(surfaces.record)),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: _mcp_detail_fields(surfaces.mcp_tool, "detail", {"name": "c"}),
    }


@dataclass(frozen=True)
class CollectionUpdateSurfaces:
    """The live types and names of the collection update: REST takes the name in the path and the settings in the body."""

    command: type
    record: type
    rest_path: str
    rest_method: str
    rest_request: type
    rest_response: type
    mcp_tool: str
    cli_command_path: tuple[str, ...]


COLLECTION_UPDATE_SURFACES = CollectionUpdateSurfaces(
    command=CollectionUpdateCommand,
    record=CollectionDetailRecord,
    rest_path="/collections/{name}",
    rest_method="patch",
    rest_request=PatchCollectionBody,
    rest_response=CollectionDetail,
    mcp_tool="update_collection",
    cli_command_path=("collection", "update"),
)


def collect_collection_update_request_fields(surfaces: CollectionUpdateSurfaces) -> LiveFields:
    """The live request fields: the command, REST's path parameters and body model, the MCP tool's inputs and the Click parameters."""
    return {
        Surface.COMMAND: leaf_names(surfaces.command),
        Surface.REST: _rest_parameters(surfaces.rest_path, surfaces.rest_method) | leaf_names(surfaces.rest_request),
        Surface.MCP: _mcp_tool_params(surfaces.mcp_tool),
        Surface.CLI: _cli_nested_command_fields(surfaces.cli_command_path),
    }


def collect_collection_update_response_fields(surfaces: CollectionUpdateSurfaces) -> LiveFields:
    """The live response fields: the service record, REST's response model and what the MCP tool answers."""
    return {
        Surface.COMMAND: frozenset(field.name for field in fields(surfaces.record)),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: _mcp_detail_fields(surfaces.mcp_tool, "update", {"collection_name": "c"}),
    }


def collect_request_fields(surfaces: FieldParitySurfaces) -> LiveFields:
    """The live request fields: the command, REST's request model, the MCP tool's inputs and the Click parameters."""
    return {
        Surface.COMMAND: leaf_names(surfaces.command),
        Surface.REST: leaf_names(surfaces.rest_request),
        Surface.MCP: _mcp_tool_params(surfaces.mcp_tool),
        Surface.CLI: _cli_command_fields(surfaces.cli_command),
    }


def collect_response_fields(surfaces: FieldParitySurfaces) -> LiveFields:
    """The live response fields: the service outcome, REST's response model and the MCP tool's response model."""
    return {
        Surface.COMMAND: leaf_names(surfaces.outcome),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: leaf_names(surfaces.mcp_response),
    }


# ---------------------------------------------------------------------------
# Jobs (plan C9 of the jobs slice): operations (list and get; resume and cancel below) on one resource, so a surface set per operation. The REST
# request is read from the live OpenAPI document (jobs take query and path parameters, not a request model), the CLI command
# sits under the ``jobs`` group, and the response source is the render's ``job_to_dict`` keys, never the domain ``IngestJob``
# (it carries off-wire fields).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class JobsFieldParitySurfaces:
    """The live types and names of one jobs operation: what each surface is read from."""

    command: type
    rest_path: str
    rest_method: str
    rest_response: type
    mcp_tool: str
    mcp_response: type
    cli_command_path: tuple[str, ...]
    is_page: bool
    """Whether the response is a page (``items[]``, ``next_cursor``, ``total``) or one job."""


JOBS_LIST_SURFACES = JobsFieldParitySurfaces(
    command=JobsListCommand,
    rest_path="/jobs",
    rest_method="get",
    rest_response=JobListResponse,
    mcp_tool="list_jobs",
    mcp_response=JobListResponse,
    cli_command_path=("jobs", "list"),
    is_page=True,
)
JOBS_GET_SURFACES = JobsFieldParitySurfaces(
    command=JobsGetCommand,
    rest_path="/jobs/{job_id}",
    rest_method="get",
    rest_response=JobResponse,
    mcp_tool="get_job",
    mcp_response=JobResponse,
    cli_command_path=("jobs", "show"),
    is_page=False,
)

# Resume and cancel (plan C9 of the job resume and cancel slice): two more operations on the one job. They share the REST path
# parameter name ``job_id`` and differ by method and path, which the surface set's ``rest_method`` and ``rest_path`` tell apart.
# The MCP tools return REST's ``JobResponse``, as ``get_job`` does.
JOBS_RESUME_SURFACES = JobsFieldParitySurfaces(
    command=JobsResumeCommand,
    rest_path="/jobs/{job_id}/resume",
    rest_method="post",
    rest_response=JobResponse,
    mcp_tool="resume_job",
    mcp_response=JobResponse,
    cli_command_path=("jobs", "resume"),
    is_page=False,
)
JOBS_CANCEL_SURFACES = JobsFieldParitySurfaces(
    command=JobsCancelCommand,
    rest_path="/jobs/{job_id}",
    rest_method="delete",
    rest_response=JobResponse,
    mcp_tool="cancel_job",
    mcp_response=JobResponse,
    cli_command_path=("jobs", "cancel"),
    is_page=False,
)

_PAGE_ITEMS_FIELD = "items"
_PAGE_ITEMS_PREFIX = f"{_PAGE_ITEMS_FIELD}{_SEQUENCE_PATH_MARK}."
_PAGE_ONLY_FIELDS = frozenset(field.name for field in fields(JobsListOutcome)) - {_PAGE_ITEMS_FIELD}
_REST_PARAMETER_LOCATIONS = frozenset({"query", "path"})


@functools.cache
def _live_openapi_document() -> dict[str, Any]:
    """The OpenAPI document of a real app, built as ``tests/server/test_openapi_snapshot.py`` builds it."""
    with tempfile.TemporaryDirectory() as directory:
        cfg = SearchConfig()
        cfg.db_path = str(Path(directory) / "search")
        # ``create_app`` resolves the API key and the key store under the data directory: without these two
        # variables an unset key generated ``~/.archon-search/.search.env`` on the developer's machine.
        isolated = {"ARCHON_SEARCH_DATA_DIR": directory, "ARCHON_SEARCH_API_KEY": secrets.token_hex(32)}
        with patch.dict(os.environ, isolated):
            return create_app(cfg, JobStore(path=Path(directory) / "jobs.json")).openapi()


def _rest_parameters(path: str, method: str) -> frozenset[str]:
    """The query and path parameter names the live OpenAPI document declares for one operation."""
    return _openapi_parameters(_live_openapi_document(), path, method)


def _openapi_parameters(document: Mapping[str, Any], path: str, method: str) -> frozenset[str]:
    path_item = document.get("paths", {}).get(path)
    if path_item is None or method not in path_item:
        raise LookupError(f"the OpenAPI document has no {method.upper()} {path} operation")
    declared = (*path_item.get("parameters", ()), *path_item[method].get("parameters", ()))
    return frozenset(parameter["name"] for parameter in declared if parameter["in"] in _REST_PARAMETER_LOCATIONS)


def _rendered_job_keys() -> frozenset[str]:
    """The keys the render puts on the wire for one job (``job_to_dict``), read from a minimal job."""
    return frozenset(job_to_dict(IngestJob(job_id="", status=JobStatus.PENDING, created_at="", updated_at="")))


def collect_jobs_request_fields(surfaces: JobsFieldParitySurfaces) -> LiveFields:
    """The live request fields of one jobs operation: the command, REST's query and path parameters, the MCP tool's inputs and the Click parameters."""
    return {
        Surface.COMMAND: leaf_names(surfaces.command),
        Surface.REST: _rest_parameters(surfaces.rest_path, surfaces.rest_method),
        Surface.MCP: _mcp_tool_params(surfaces.mcp_tool),
        Surface.CLI: _cli_nested_command_fields(surfaces.cli_command_path),
    }


def collect_jobs_response_fields(surfaces: JobsFieldParitySurfaces) -> LiveFields:
    """The live response fields of one jobs operation: the render's keys, REST's response model and the MCP tool's response model."""
    keys = _rendered_job_keys()
    page = frozenset(f"{_PAGE_ITEMS_PREFIX}{key}" for key in keys) | _PAGE_ONLY_FIELDS
    source = page if surfaces.is_page else keys
    return {
        Surface.COMMAND: source,
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: leaf_names(surfaces.mcp_response),
    }


# ---------------------------------------------------------------------------
# Keys (plan C9 of the keys slice): four operations on the key resource, so a surface set per operation. The REST request is the
# body model (create, rotate) joined with the live OpenAPI query and path parameters (list, revoke). The response source is the
# service outcome's leaves (a ``KeyView`` nests under ``key`` on create and under ``keys[]`` on list) plus the leaves the shared
# render sets to a fixed value and the outcome therefore does not carry (``status`` on revoke and rotate). The MCP tools return
# REST's response model, as the jobs tools do.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KeysFieldParitySurfaces:
    """The live types and names of one keys operation: what each surface is read from."""

    command: type
    outcome: type
    rest_path: str
    rest_method: str
    rest_request: type | None
    """The REST body model, or ``None`` for an operation whose request is only query and path parameters."""
    rest_response: type
    mcp_tool: str
    mcp_response: type
    cli_command_path: tuple[str, ...]
    fixed_response_leaves: tuple[str, ...] = ()
    """Top-level wire leaves the render sets to a constant, so the service outcome has no field for them; :func:`check_fixed_response_leaves` guards each."""


KEYS_CREATE_SURFACES = KeysFieldParitySurfaces(
    command=KeysCreateCommand,
    outcome=KeysCreateOutcome,
    rest_path="/keys",
    rest_method="post",
    rest_request=KeyCreateRequest,
    rest_response=KeyCreateResponse,
    mcp_tool="create_key",
    mcp_response=KeyCreateResponse,
    cli_command_path=("key", "create"),
)
KEYS_LIST_SURFACES = KeysFieldParitySurfaces(
    command=KeysListCommand,
    outcome=KeysListOutcome,
    rest_path="/keys",
    rest_method="get",
    rest_request=None,
    rest_response=KeyListResponse,
    mcp_tool="list_keys",
    mcp_response=KeyListResponse,
    cli_command_path=("key", "list"),
)
KEYS_REVOKE_SURFACES = KeysFieldParitySurfaces(
    command=KeysRevokeCommand,
    outcome=KeysRevokeOutcome,
    rest_path="/keys/{key_id}",
    rest_method="delete",
    rest_request=None,
    rest_response=KeyRevokeResponse,
    mcp_tool="revoke_key",
    mcp_response=KeyRevokeResponse,
    cli_command_path=("key", "revoke"),
    fixed_response_leaves=("status",),
)
KEYS_ROTATE_SURFACES = KeysFieldParitySurfaces(
    command=KeysRotateCommand,
    outcome=KeysRotateOutcome,
    rest_path="/keys/rotate",
    rest_method="post",
    rest_request=KeyRotateRequest,
    rest_response=KeyRotateResponse,
    mcp_tool="rotate_key",
    mcp_response=KeyRotateResponse,
    cli_command_path=("key", "rotate"),
    fixed_response_leaves=("status",),
)


def collect_keys_request_fields(surfaces: KeysFieldParitySurfaces) -> LiveFields:
    """The live request fields of one keys operation: the command, REST's body model and query and path parameters, the MCP tool's inputs and the Click parameters."""
    body = leaf_names(surfaces.rest_request) if surfaces.rest_request is not None else frozenset()
    return {
        Surface.COMMAND: leaf_names(surfaces.command),
        Surface.REST: body | _rest_parameters(surfaces.rest_path, surfaces.rest_method),
        Surface.MCP: _mcp_tool_params(surfaces.mcp_tool),
        Surface.CLI: _cli_nested_command_fields(surfaces.cli_command_path),
    }


def check_fixed_response_leaves(surfaces: KeysFieldParitySurfaces) -> None:
    """Refuse a fixed leaf that is not a constant of the wire: absent from the outcome, and a single-value ``Literal`` on REST's response model.

    A fixed leaf is added to the outcome's leaves by hand, so without this check any wire leaf could be declared fixed and
    escape the outcome comparison.
    """
    outcome_leaves = leaf_names(surfaces.outcome)
    for leaf in surfaces.fixed_response_leaves:
        if leaf in outcome_leaves:
            raise ValueError(f"fixed response leaf {leaf!r} is a field of {surfaces.outcome.__name__}, so it is not fixed by the render")
        field = surfaces.rest_response.model_fields.get(leaf) if issubclass(surfaces.rest_response, BaseModel) else None
        if field is None:
            raise ValueError(f"fixed response leaf {leaf!r} is not a top-level field of {surfaces.rest_response.__name__}")
        if typing.get_origin(field.annotation) is not typing.Literal or len(typing.get_args(field.annotation)) != 1:
            raise ValueError(f"fixed response leaf {leaf!r} of {surfaces.rest_response.__name__} is not a single-value Literal")


def collect_keys_response_fields(surfaces: KeysFieldParitySurfaces) -> LiveFields:
    """The live response fields of one keys operation: the outcome and the render's fixed leaves, REST's response model and the MCP tool's response model."""
    check_fixed_response_leaves(surfaces)
    return {
        Surface.COMMAND: leaf_names(surfaces.outcome) | frozenset(surfaces.fixed_response_leaves),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: leaf_names(surfaces.mcp_response),
    }


# ---------------------------------------------------------------------------
# Documents list (roadmap S10), delete (roadmap S11) and expiring list (roadmap S12): REST takes path and query parameters,
# read from the live OpenAPI document; the MCP tools declare plain dicts, so their response fields are read from what they answer.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DocumentsFieldParitySurfaces:
    """The live types and names of one documents operation: what each surface is read from."""

    command: type
    outcome: type
    rest_path: str
    rest_method: str
    rest_response: type
    mcp_tool: str
    mcp_response_fields: Callable[[str], frozenset[str]]
    """Reads the leaf keys of what the real MCP tool (named by ``mcp_tool``) answers."""
    cli_command_path: tuple[str, ...]


def _mcp_document_list_fields(tool_name: str) -> frozenset[str]:
    """The leaf keys the real MCP tool answers, over a service that lists one document."""
    document = DocumentInfo(doc_id="d", source_path="p", chunk_count=1, indexed_at="", scopes=[])
    service = MagicMock()
    service.list = AsyncMock(return_value=DocumentsListOutcome(items=(document,), next_cursor=None, total=1))
    answer = _mcp_answer("build_documents_service", tool_name, service, {"collection": "c"})
    return _answer_leaf_names(answer)


def _mcp_document_delete_fields(tool_name: str) -> frozenset[str]:
    """The leaf keys the real MCP tool answers, over a service that removes one chunk."""
    service = MagicMock()
    service.delete = AsyncMock(return_value=DocumentsDeleteOutcome(deleted=1))
    answer = _mcp_answer("build_documents_service", tool_name, service, {"collection": "c", "doc_id": "d"})
    return _answer_leaf_names(answer)


def _mcp_document_expiring_fields(tool_name: str) -> frozenset[str]:
    """The leaf keys the real MCP tool answers, over a service that lists one expiring file."""
    document = ExpiringDocumentInfo(
        doc_id="d", source_path="p", earliest_expires_at="", expiring_chunk_count=1, chunk_count=1, overdue=False
    )
    service = MagicMock()
    service.list_expiring = AsyncMock(
        return_value=DocumentsExpiringOutcome(within_hours=24, items=(document,), next_cursor=None, total=1)
    )
    answer = _mcp_answer("build_documents_service", tool_name, service, {"collection": "c"})
    return _answer_leaf_names(answer)


def _mcp_collection_delete_fields(tool_name: str) -> frozenset[str]:
    """The leaf keys the real MCP tool answers, over a service that removes the collection."""
    service = MagicMock()
    service.delete = AsyncMock(return_value=CollectionDeleteOutcome(name="c"))
    answer = _mcp_answer("build_collection_registry_service_from_state", tool_name, service, {"collection": "c"})
    return _answer_leaf_names(answer)


def _answer_leaf_names(answer: Mapping[str, Any], prefix: str = "") -> frozenset[str]:
    """The dotted leaf keys of a wire answer, named as :func:`leaf_names` names a model's (a list of objects adds ``[]``)."""
    names: set[str] = set()
    for key, value in answer.items():
        if isinstance(value, dict) and value:
            names |= _answer_leaf_names(value, f"{prefix}{key}.")
        elif isinstance(value, list) and value and all(isinstance(entry, dict) for entry in value):
            for entry in value:
                names |= _answer_leaf_names(entry, f"{prefix}{key}{_SEQUENCE_PATH_MARK}.")
        else:
            names.add(f"{prefix}{key}")
    return frozenset(names)


DOCUMENTS_LIST_SURFACES = DocumentsFieldParitySurfaces(
    command=DocumentsListCommand,
    outcome=DocumentsListOutcome,
    rest_path="/collections/{name}/documents",
    rest_method="get",
    rest_response=DocumentListResponse,
    mcp_tool="list_documents",
    mcp_response_fields=_mcp_document_list_fields,
    cli_command_path=("document", "list"),
)
DOCUMENTS_EXPIRING_SURFACES = DocumentsFieldParitySurfaces(
    command=DocumentsExpiringCommand,
    outcome=DocumentsExpiringOutcome,
    rest_path="/collections/{name}/expiring",
    rest_method="get",
    rest_response=ExpiringDocumentsResponse,
    mcp_tool="list_expiring_documents",
    mcp_response_fields=_mcp_document_expiring_fields,
    cli_command_path=("document", "expiring"),
)
DOCUMENTS_DELETE_SURFACES = DocumentsFieldParitySurfaces(
    command=DocumentsDeleteCommand,
    outcome=DocumentsDeleteOutcome,
    rest_path="/collections/{name}/documents/{doc_id}",
    rest_method="delete",
    rest_response=DocumentDeleteResponse,
    mcp_tool="delete_document",
    mcp_response_fields=_mcp_document_delete_fields,
    cli_command_path=("document", "delete"),
)


COLLECTION_DELETE_SURFACES = DocumentsFieldParitySurfaces(
    command=CollectionDeleteCommand,
    outcome=CollectionDeleteOutcome,
    rest_path="/collections/{name}",
    rest_method="delete",
    rest_response=DeleteResponse,
    mcp_tool="delete_collection",
    mcp_response_fields=_mcp_collection_delete_fields,
    cli_command_path=("collection", "remove"),
)


@dataclass(frozen=True)
class CollectionAddSurfaces:
    """The live types and names of the collection add: REST takes a body model; the outcome is the ingest job."""

    command: type
    rest_request: type
    rest_response: type
    mcp_tool: str
    cli_command_path: tuple[str, ...]


COLLECTION_ADD_SURFACES = CollectionAddSurfaces(
    command=CollectionAddCommand,
    rest_request=AddCollectionRequest,
    rest_response=JobResponse,
    mcp_tool="add_collection",
    cli_command_path=("collection", "add"),
)


def _mcp_collection_add_fields(tool_name: str) -> frozenset[str]:
    """The leaf keys the real MCP tool answers, over a service that starts a job."""
    service = MagicMock()
    job = IngestJob(job_id="j", status=JobStatus.PENDING, created_at="", updated_at="", namespace="default")
    service.add = AsyncMock(return_value=job)
    answer = _mcp_answer("build_collection_registry_service_from_state", tool_name, service, {"path": "/p"})
    return _answer_leaf_names(answer)


def collect_collection_add_request_fields(surfaces: CollectionAddSurfaces) -> LiveFields:
    """The live request fields: the command, REST's body model, the MCP tool's inputs and the Click parameters.

    The command is flat and names types imported for type checking only, so its field names are read unresolved.
    """
    return {
        Surface.COMMAND: frozenset(field.name for field in fields(surfaces.command)),
        Surface.REST: leaf_names(surfaces.rest_request),
        Surface.MCP: _mcp_tool_params(surfaces.mcp_tool),
        Surface.CLI: _cli_nested_command_fields(surfaces.cli_command_path),
    }


def collect_collection_add_response_fields(surfaces: CollectionAddSurfaces) -> LiveFields:
    """The live response fields: the job render's keys, REST's response model and what the MCP tool answers."""
    return {
        Surface.COMMAND: _rendered_job_keys(),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: _mcp_collection_add_fields(surfaces.mcp_tool),
    }


@dataclass(frozen=True)
class ReindexSurfaces:
    """The live types and names of a reindex operation: a path parameter (and maybe a body) in, the job out."""

    command: type
    rest_path: str
    rest_request: type | None
    rest_response: type
    mcp_tool: str
    service_method: str
    cli_command_path: tuple[str, ...]


REINDEX_SURFACES = ReindexSurfaces(
    command=ReindexCommand,
    rest_path="/collections/{name}/reindex",
    rest_request=None,
    rest_response=JobResponse,
    mcp_tool="reindex_collection",
    service_method="reindex",
    cli_command_path=("collection", "reindex"),
)

METADATA_REINDEX_SURFACES = ReindexSurfaces(
    command=MetadataReindexCommand,
    rest_path="/collections/{name}/reindex-metadata",
    rest_request=ReindexMetadataRequest,
    rest_response=JobResponse,
    mcp_tool="reindex_metadata",
    service_method="reindex_metadata",
    cli_command_path=("collection", "reindex-metadata"),
)


def _mcp_reindex_job_fields(surfaces: ReindexSurfaces) -> frozenset[str]:
    """The leaf keys the real MCP tool answers, over a service that starts a job."""
    service = MagicMock()
    job = IngestJob(job_id="j", status=JobStatus.RUNNING, created_at="", updated_at="", namespace="default")
    setattr(service, surfaces.service_method, AsyncMock(return_value=job))
    return frozenset(
        _mcp_answer("build_reindex_service_from_state", surfaces.mcp_tool, service, {"collection": "c"})
    )


def collect_reindex_request_fields(surfaces: ReindexSurfaces) -> LiveFields:
    """The live request fields: the command, REST's path parameter and body, the MCP tool's inputs and the Click parameters."""
    body = frozenset() if surfaces.rest_request is None else leaf_names(surfaces.rest_request)
    return {
        Surface.COMMAND: frozenset(field.name for field in fields(surfaces.command)),
        Surface.REST: _rest_parameters(surfaces.rest_path, "post") | body,
        Surface.MCP: _mcp_tool_params(surfaces.mcp_tool),
        Surface.CLI: _cli_nested_command_fields(surfaces.cli_command_path),
    }


def collect_reindex_response_fields(surfaces: ReindexSurfaces) -> LiveFields:
    """The live response fields: the job render's keys, REST's response model and what the MCP tool answers."""
    return {
        Surface.COMMAND: _rendered_job_keys(),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: _mcp_reindex_job_fields(surfaces),
    }


def collect_documents_request_fields(surfaces: DocumentsFieldParitySurfaces) -> LiveFields:
    """The live request fields: the command, REST's path and query parameters, the MCP tool's inputs and the Click parameters."""
    return {
        Surface.COMMAND: leaf_names(surfaces.command),
        Surface.REST: _rest_parameters(surfaces.rest_path, surfaces.rest_method),
        Surface.MCP: _mcp_tool_params(surfaces.mcp_tool),
        Surface.CLI: _cli_nested_command_fields(surfaces.cli_command_path),
    }


def collect_documents_response_fields(surfaces: DocumentsFieldParitySurfaces) -> LiveFields:
    """The live response fields: the service outcome, REST's response model and what the MCP tool answers."""
    return {
        Surface.COMMAND: leaf_names(surfaces.outcome),
        Surface.REST: leaf_names(surfaces.rest_response),
        Surface.MCP: surfaces.mcp_response_fields(surfaces.mcp_tool),
    }


# ---------------------------------------------------------------------------
# Ingest (roadmap S16): REST takes a body model and answers the job ticket, so its item fields are read from what the job
# task writes into the job's ``file_results``; the three MCP tools share one command and answer IngestResultSchema items.
# ---------------------------------------------------------------------------

_DOCUMENTS_FIELD = "documents"
_DOCUMENTS_PREFIX = f"{_DOCUMENTS_FIELD}{_SEQUENCE_PATH_MARK}."


@dataclass(frozen=True)
class IngestSurfaces:
    """The live types and names of the ingest."""

    command: type
    document: type
    result: type
    rest_request: type
    mcp_tools: tuple[str, ...]
    mcp_response: type
    cli_command: str


INGEST_SURFACES = IngestSurfaces(
    command=IngestCommand,
    document=IngestDocument,
    result=ItemResult,
    rest_request=IngestRequest,
    mcp_tools=("ingest_file", "ingest_directory", "ingest_documents"),
    mcp_response=IngestResultSchema,
    cli_command="ingest",
)


def collect_ingest_mcp_tool_fields(surfaces: IngestSurfaces, tool_name: str) -> frozenset[str]:
    """The input properties of one ingest tool, ``documents`` opened into the properties of its items."""
    if tool_name not in surfaces.mcp_tools:
        raise LookupError(f"{tool_name!r} is not an ingest tool")
    schema = registered_tools(MagicMock(spec=KeyStore))[tool_name].to_mcp_tool().input_schema
    names: set[str] = set()
    for name, prop in schema["properties"].items():
        if name != _DOCUMENTS_FIELD:
            names.add(name)
            continue
        items = prop["items"]
        if "$ref" in items:
            items = schema["$defs"][items["$ref"].rpartition("/")[2]]
        names |= {f"{_DOCUMENTS_PREFIX}{item_name}" for item_name in items["properties"]}
    return frozenset(names)


def collect_ingest_request_fields(surfaces: IngestSurfaces) -> LiveFields:
    """The live request fields: the command, REST's body model, the inputs of all three MCP tools and the Click parameters.

    The command names types imported for type checking only, so its field names are read unresolved.
    """
    command = {field.name for field in fields(surfaces.command)} - {_DOCUMENTS_FIELD}
    command |= {f"{_DOCUMENTS_PREFIX}{field.name}" for field in fields(surfaces.document)}
    return {
        Surface.COMMAND: frozenset(command),
        Surface.REST: leaf_names(surfaces.rest_request),
        Surface.MCP: frozenset().union(*(collect_ingest_mcp_tool_fields(surfaces, tool) for tool in surfaces.mcp_tools)),
        Surface.CLI: _cli_command_fields(surfaces.cli_command),
    }


def _job_result_item_fields(result_type: type) -> frozenset[str]:
    """The keys of one ``file_results`` entry the real ingest job task writes for an item that was not added."""
    item = result_type(doc_id="d", source_path="p", status="error", chunks_created=0, error="e")
    executor = ingest_job.IngestExecutor(locks_per_write=False, execute=AsyncMock(return_value=[item]))
    command = IngestCommand(collection="c", ingested_by="http", path_kind="any", path="/p")
    with tempfile.TemporaryDirectory() as directory:
        store = JobStore(path=Path(directory) / "jobs.json")
        job_id = store.create(namespace="default", collection="c", path="/p").job_id
        ingest = JobIngest(job_id, "default", ResolvedIngest(command, "/p"), cancel_if_unstarted=False)
        asyncio.run(ingest_job.run_ingest_job(ingest, None, executor, job_store=store, pipeline=None))
        (entry,) = store.get(job_id).result["file_results"]
    return frozenset(entry)


def collect_ingest_response_fields(surfaces: IngestSurfaces) -> LiveFields:
    """The live item fields: the service's ``ItemResult``, what the job result lists and the MCP tools' response model."""
    return {
        Surface.COMMAND: frozenset(field.name for field in fields(surfaces.result)),
        Surface.REST: _job_result_item_fields(surfaces.result),
        Surface.MCP: leaf_names(surfaces.mcp_response),
    }
