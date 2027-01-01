"""Adapter-thinness scan (plan S56/S77, BE-30; search with context S44) and its unit tests.

After the service-layer slice the Search adapters only convert transport input into a command and a result or
error into a wire form; so do the search-with-context ones. This scan keeps them there: none may reach for the
validators, the request-scoped HyDE, the search budget or the telemetry entry factories, which ``SearchService`` owns
(see :data:`FORBIDDEN_MODULES`).

The scope differs per adapter. ``routes_search.py``, ``routes_search_with_context.py``, ``routes_explain.py`` and the OpenAI
shim's ``routes_openai_shim.py`` are scanned whole-module: no import of a forbidden module anywhere in the file. ``mcp.py``
keeps its forbidden imports for the other tools, so only the ``search``, ``search_with_context``,
``explain`` and ingest tool bodies (and those named below) are scanned: the names one uses that resolve to a forbidden module (and any forbidden import written
inside it). The boundary allowlist of ``tests/test_layer_import_boundary.py`` is not touched; this is a separate test.

``routes_jobs.py`` (the jobs REST adapter) joins the whole-module set and the ``list_jobs``, ``get_job``, ``resume_job`` and
``cancel_job`` tool bodies the scanned MCP set.

A second check (:func:`store_call_violations`) scans only the ``resume_job`` and ``delete_job`` handler bodies of
``routes_jobs.py`` and the ``resume_job`` and ``cancel_job`` tool bodies of ``mcp.py`` for a job-store use: the service owns
every ``JobStore`` call of resume and cancel. It cannot be module-wide, since both modules keep other store writes (the ingest
retry, the export and import tools). It matches names, not types, so a store reached under another name or inside
a helper the body calls is a blind spot.

A third check (:func:`keys_name_violations`, S43; it joins the two above) scans the four handlers of ``routes_keys.py`` and the four key tool bodies of
``mcp.py`` (``create_key``, ``list_keys``, ``revoke_key``, ``rotate_key``) for a key-store name or a policy-function name: the
service owns every ``KeyStore`` call and every authorization rule. It is a whole-name check in the style of the store-call scan,
with no helper-taint walk and no import ban on ``services/authz``: ``_get_request_identity`` (whose ``AuthIdentity`` annotation
comes from there), ``FOREIGN_NAMESPACE_DETAIL`` (the text of the kept ``403`` OpenAPI response) and the kept
``require_admin_dependency`` of ``POST /keys/rotate`` (a different whole name from ``require_admin``) stay allowed. Like the
store-call scan it matches names, not types, so a store or policy reached inside a helper is a blind spot. It does see a
module-level alias of a banned name (an aliased import, an assignment, a string constant) and a string constant naming one
(``getattr(state, "key_store")``). The inline ``caller.admin`` check is outside the scan: it is a field read, not a banned name.

A fourth check (:func:`service_name_violations`) scans the ``list_collections`` bodies of ``routes_collections.py`` and
``mcp.py`` for the names in :data:`_LIST_BANNED_NAMES` (counts, metadata reads, configured folders, the indexing state, the
visibility and status rules, ``DEFAULT_NAMESPACE`` and the string ``"default"``), matched as the keys names are (both checks
read names with :func:`banned_name_violations`'s rules): ``CollectionsService`` owns membership, counts and status, and the
module ban list alone would pass any list body. Unlike the keys check it follows helpers; the service factory
``_shared_collections_service`` may name ``state_store``, which it hands to the service.

The same check covers the detail bodies (S9), ``get_collection_info`` of ``routes_collections.py`` and the
``get_collection_meta`` tool of ``mcp.py``, for those names plus ``lookup_visible``, ``get_acl_stats`` and
``is_valid_collection_name`` (:data:`_DETAIL_BANNED_NAMES`). The tool's own name is one of them, so the string it passes to
``_render_detail`` or ``_schema_error``, which name the tool in the schema error, is allowed, and only that.

The same check covers the document list bodies (S10), ``list_collection_documents`` of ``routes_collections.py`` and the
``list_documents`` tool of ``mcp.py``, for the detail names plus the chunk-table reads, the store under either name, name validation,
the chunk ACL rule and the default collection (:data:`_DOCUMENT_BANNED_NAMES`): ``DocumentsService`` owns them. The MCP
tool is named like the banned store method, so the same own-name string is allowed. The factories
``_shared_documents_service`` and ``_shared_collections_service`` may name ``store``, which they hand to their service
(the documents factory also ``pipeline``).

The delete bodies (S11), ``delete_collection_document`` of ``routes_collections.py`` and the ``delete_document`` tool of
``mcp.py``, are scanned for those document names plus ``delete_document``, ``pipeline``, ``collection_owners`` and
``is_valid_doc_id`` (:data:`_DELETE_BANNED_NAMES`); the tool's own-name string is allowed too.

The collection delete bodies (roadmap S14), ``remove_collection`` of ``routes_collections.py`` and the
``delete_collection`` tool of ``mcp.py``, are scanned for the detail names plus the table drop and row delete, the config
lists and their save, the admin rule, the collection lock and the two writer checks (:data:`_REMOVE_BANNED_NAMES`):
``CollectionRegistryService`` owns them.

The collection add bodies (roadmap S15), ``add_collection`` of ``routes_collections.py`` and of ``mcp.py``, are scanned
for the delete names plus the ingest slot and task, the path and model checks, the row write, the name record and the job
store (:data:`_ADD_BANNED_NAMES`).

The metadata reindex bodies (roadmap S18), ``reindex_metadata`` of ``routes_collections.py`` and of ``mcp.py``, are
scanned for the visibility rule, the lock, the job store, job creation and the task start
(:data:`_REFRESH_BANNED_NAMES`): ``ReindexService`` owns them.

The reindex bodies (roadmap S17), ``reindex_collection`` of ``routes_collections.py`` and of ``mcp.py``, are scanned for
the refresh names plus the reindex job, its pointer, the folder read and the model switch (:data:`_REINDEX_BANNED_NAMES`):
``ReindexService`` owns them.

The ingest bodies (roadmap S16), ``ingest`` of ``routes_jobs.py`` and the ``ingest_file``, ``ingest_directory`` and
``ingest_documents`` tools of ``mcp.py``, are scanned for the path, pattern, field, kind and size checks, the slot, lock and
job store, the pipeline, embedder and collection row, and the core exceptions (:data:`_INGEST_BANNED_NAMES`):
``IngestService`` owns them. A tool is named like a pipeline method and passes that name to ``_ingest``; that one string is
allowed. REST's field validators live on ``IngestRequest``, outside the handler body.

The expiring list body (S12), ``list_expiring_documents`` of ``routes_collections.py``, is scanned for the document names
plus the two expiring store method names, ``datetime``, ``timedelta``, ``normalize_iso_utc`` and the default window
(:data:`_EXPIRING_BANNED_NAMES`): the window and the clock are the service's.

The update bodies (roadmap S13), ``patch_collection`` of ``routes_collections.py`` and the ``update_collection`` tool of
``mcp.py``, are scanned for the detail names plus the row lock and write, the vector size read, the model check and the job
store (:data:`_UPDATE_BANNED_NAMES`): ``CollectionsService.update`` owns them. The collections factory may name
``job_store``, which it hands to the service.

Accepted blind spots of the import scan (a syntactic scan): ``importlib.import_module``, ``__import__``, ``getattr`` on a
module, ``from pkg import *``, a module alias (``_v = validators``), a local name that shadows an import, and a forbidden module reached through an
attribute of an allowed one (``services.container`` re-exporting it). A violation whose module reads ``helper X`` means the
scanned tool calls the function ``X``, which uses a forbidden module.
"""
from __future__ import annotations

import ast
import tempfile
import textwrap
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import NamedTuple

import pytest

from tests.test_layer_import_boundary import _REPO_ROOT, _absolute_module

_PKG = "archon_search"
FORBIDDEN_MODULES = (
    f"{_PKG}.services.validators",
    f"{_PKG}.services.request_hyde",
    f"{_PKG}.services.search_budget",
    f"{_PKG}.telemetry.entry",
)
_TELEMETRY = f"{_PKG}.telemetry"
_TELEMETRY_ENTRY = f"{_TELEMETRY}.entry"
_SERVER = f"{_PKG}/server"
_ROUTES_SEARCH = f"{_SERVER}/routes_search.py"
_SHIM = f"{_SERVER}/routes_openai_shim.py"
_MCP = f"{_SERVER}/mcp.py"
_ROUTES_SEARCH_WITH_CONTEXT = f"{_SERVER}/routes_search_with_context.py"
_ROUTES_EXPLAIN = f"{_SERVER}/routes_explain.py"
_ROUTES_ROUTE = f"{_SERVER}/routes_route.py"
_ROUTES_JOBS = f"{_SERVER}/routes_jobs.py"
_ROUTES_COLLECTIONS = f"{_SERVER}/routes_collections.py"
_MCP_SCANNED_TOOLS = (
    "search", "search_with_context", "explain", "route", "list_jobs", "get_job", "resume_job", "cancel_job",
    "ingest_file", "ingest_directory", "ingest_documents",
)
# Store-call scope: only these four bodies hold no ``JobStore`` use (the route module keeps the maintenance retry,
# and the MCP module keeps the export and import tools, which write the store).
_STORE_CALL_MCP_TOOLS = ("resume_job", "cancel_job")
_STORE_CALL_ROUTE_HANDLERS = ("resume_job", "delete_job")
_STORE_NAMES = frozenset({"job_store", "_job_store", "JobStore"})
_STORE_HELPERS = frozenset({"persist_job_status", "finish_requested_cancel", "is_cancelling"})
# Keys scope (S43): the four handlers and the four tool bodies named alike, none of which holds a key-store or a policy name.
_ROUTES_KEYS = f"{_SERVER}/routes_keys.py"
_KEYS_FUNCTIONS = ("create_key", "list_keys", "revoke_key", "rotate_key")
_KEYS_STORE_NAMES = frozenset(
    {"key_store", "_key_store", "KeyStore", "rotate_and_persist_default_key", "resolve_rotation_key_file"}
)
_KEYS_POLICY_NAMES = frozenset(
    {"authorize_key_create", "authorize_key_listing_namespace", "can_manage_key", "caller_may_revoke", "require_admin"}
)
# List scope (S8): the two list bodies hold no counting, metadata read or namespace test; ``CollectionsService`` owns them.
_LIST_FUNCTION = "list_collections"
_LIST_BANNED_NAMES = frozenset(
    {
        "count_chunks",
        "count_documents",
        "get_all_collections_meta",
        "get_collection_meta",
        "configured_collection_paths",
        "state_store",
        "recorded_statuses",
        "collection_status",
        "is_visible",
        "DEFAULT_NAMESPACE",
        "default",
    }
)
# Detail scope (S9): the two detail bodies hold none of the list names, nor the one-collection visibility and ACL reads.
_DETAIL_ROUTE_HANDLER = "get_collection_info"
_DETAIL_MCP_TOOL = "get_collection_meta"
_DETAIL_BANNED_NAMES = _LIST_BANNED_NAMES | {"lookup_visible", "get_acl_stats", "is_valid_collection_name"}
# Documents scope (S10): the two document list bodies hold none of the detail names, no chunk-table read, no store, no
# name validation or chunk ACL rule and no default collection; ``DocumentsService`` owns them.
_DOCUMENTS_ROUTE_HANDLER = "list_collection_documents"
_DOCUMENTS_MCP_TOOL = "list_documents"
_DOCUMENT_BANNED_NAMES = _DETAIL_BANNED_NAMES | {
    "list_documents",
    "list_chunk_ids",
    "search_store",
    "store",
    "_validate_collection",
    "_validate_namespace",
    "is_acl_allowed",
    "default_collection",
}
# Delete scope: the delete body also holds no delete call, pipeline, owner lookup or document-ID check.
_DELETE_ROUTE_HANDLER = "delete_collection_document"
_DELETE_MCP_TOOL = "delete_document"
_DELETE_BANNED_NAMES = _DOCUMENT_BANNED_NAMES | {"delete_document", "pipeline", "collection_owners", "is_valid_doc_id"}
# Collection delete scope: the two bodies hold no store write, config list, lock or writer check.
_REMOVE_ROUTE_HANDLER = "remove_collection"
_REMOVE_MCP_TOOL = "delete_collection"
_REMOVE_BANNED_NAMES = _DETAIL_BANNED_NAMES | {
    "drop_collection",
    "delete_collection_meta",
    "configured_collection_paths",
    "save_config",
    "lock_for",
    "acquire_collection_lock",
    "acquire_collection_lock_or_503",
    "has_active_writer",
    "find_active_collection_job",
    "store",
    "search_store",
    "require_admin",
    "admin",
    "pinned_collections",
    "collections",
}
# Collection add scope: the two bodies also hold no ingest slot or task, path or model check, row, name or job write.
_ADD_ROUTE_HANDLER = "add_collection"
_ADD_MCP_TOOL = "add_collection"
_ADD_BANNED_NAMES = _REMOVE_BANNED_NAMES | {
    "reserve_ingest_slot",
    "run_ingest",
    "start_tracked",
    "validate_ingest_source",
    "supported_model_dimension",
    "update_collection_meta",
    "record_folder_names",
    "job_store",
}
# Metadata reindex scope (roadmap S18): the route and the tool build a command and render the job. ``reindex_metadata`` is
# not banned: the store method, both adapters and the service method share that name.
_REFRESH_ADAPTER = "reindex_metadata"
_REFRESH_BANNED_NAMES = frozenset(
    {
        "configured_collection_paths",
        "lookup_visible",
        "get_collection_meta",
        "update_collection_meta",
        "locked_collection_meta",
        "lock_for",
        "acquire_collection_lock",
        "acquire_collection_lock_or_503",
        "create_collection_job",
        "refuse_active_job_or_fail_legacy",
        "metadata_reindex_job_id",
        "create_metadata_reindex",
        "job_store",
        "persist_job_status",
        "start_task",
        "start_tracked",
        "ReindexResult",
        "JobStatus",
    }
)
# Reindex scope (roadmap S17): as the refresh; the readiness check of the store, pipeline and embedder cache stays in the adapter.
_REINDEX_ADAPTER = "reindex_collection"
_REINDEX_BANNED_NAMES = _REFRESH_BANNED_NAMES | {
    "create_reindex",
    "reindex_job_id",
    "pending_embedding_model",
    "ingest_directory",
    "get_or_load",
}
# Ingest scope (roadmap S16): the route and the three tool bodies build a command and render the outcome: no path, pattern or
# field check, no slot, lock or job, no pipeline, embedder or size rule and no core exception; ``IngestService`` owns them.
# Each tool is named like the pipeline method it must not call and passes that name to ``_ingest``: that one string is allowed.
_INGEST_ROUTE_HANDLER = "ingest"
_INGEST_MCP_TOOLS = ("ingest_file", "ingest_directory", "ingest_documents")
_INGEST_OWN_NAME_CALLS = frozenset({"_ingest"})
_INGEST_BANNED_NAMES = frozenset(
    {
        *_INGEST_MCP_TOOLS,
        "validate_ingest_source",
        "validate_ingest_path",
        "validate_glob_pattern",
        "unsafe_path_detail",
        "unsafe_glob_detail",
        "resolve",
        "is_file",
        "is_dir",
        "getsize",
        "max_file_mb",
        "collection_problem",
        "chunk_ttl_problem",
        "chunk_scopes_problem",
        "is_valid_collection_name",
        "_validate_segment_safe",
        "reserve_ingest_slot",
        "run_ingest",
        "start_tracked",
        "acquire_collection_lock",
        "acquire_collection_lock_or_503",
        "collection_writer",
        "locked_collection_meta",
        "lock_for",
        "job_store",
        "persist_job_status",
        "pipeline",
        "search_store",
        "embedder_cache",
        "get_or_load",
        "resolve_active_model",
        "get_collection_meta",
        "update_collection_meta",
        "assert_collection_creatable",
        "CollectionOwnershipError",
        "StoreBusyError",
        "EmbedderNotReadyError",
        "IngestTooManyFilesError",
        "PathUnsafeError",
    }
)
# Expiring scope: the expiring list body also holds no expiring store read and no clock or date arithmetic. The handler
# is itself named like the new store method; a function's own definition name is not a use.
_EXPIRING_ROUTE_HANDLER = "list_expiring_documents"
_EXPIRING_MCP_TOOL = "list_expiring_documents"
_EXPIRING_BANNED_NAMES = _DOCUMENT_BANNED_NAMES | {
    "list_expiring_documents",
    "query_expiring_chunks",
    "datetime",
    "timedelta",
    "normalize_iso_utc",
    "EXPIRING_DEFAULT_WITHIN_HOURS",
}
# The MCP tool is named like a banned store method and passes that name to its render, which names it in the schema error:
# that one string is allowed.
_OWN_NAME_CALLS = frozenset({"_render_detail", "_schema_error"})
# Update scope (roadmap S13): the two update bodies hold none of the detail names, no row write or lock, no size or model
# check and no job store; ``CollectionsService.update`` owns them.
_UPDATE_ROUTE_HANDLER = "patch_collection"
_UPDATE_MCP_TOOL = "update_collection"
_UPDATE_BANNED_NAMES = _DETAIL_BANNED_NAMES | {
    "locked_collection_meta",
    "update_collection_meta",
    "get_stored_vector_dimension",
    "validate_embedding_model",
    "job_store",
}
# What a helper a scanned body calls may name: the factory passes the stores on to the service.
_SERVICE_HELPER_ALLOWED = {
    "_shared_collections_service": frozenset({"state_store", "store", "job_store"}),
    "_shared_documents_service": frozenset({"store", "pipeline"}),
}
_WHOLE_MODULE_ADAPTERS = (_ROUTES_SEARCH, _ROUTES_SEARCH_WITH_CONTEXT, _ROUTES_EXPLAIN, _ROUTES_ROUTE, _ROUTES_JOBS, _SHIM)


class ThinnessViolation(NamedTuple):
    """A forbidden module an adapter uses in its scope: the file, the module and the scope that was scanned."""

    file: str
    module: str
    scope: str


@cache
def _telemetry_reexports() -> frozenset[str]:
    """Names ``archon_search.telemetry`` re-exports from ``telemetry.entry``: importing one is importing the entry module."""
    init = _REPO_ROOT / _PKG / "telemetry" / "__init__.py"
    tree = ast.parse(init.read_text(encoding="utf-8"), filename=str(init))
    return frozenset(
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == _TELEMETRY_ENTRY
        for alias in node.names
    )


def _canonical(module: str) -> str:
    """`archon_search.telemetry.TelemetryEntry` (a re-export) is `archon_search.telemetry.entry.TelemetryEntry`."""
    package, _, name = module.rpartition(".")
    if package == _TELEMETRY and name in _telemetry_reexports():
        return f"{_TELEMETRY_ENTRY}.{name}"
    return module


def _forbidden_prefix(module: str) -> str | None:
    """The forbidden module that `module` is, or lives under; None when it is neither."""
    module = _canonical(module)
    return next((f for f in FORBIDDEN_MODULES if module == f or module.startswith(f"{f}.")), None)


def _import_targets(node: ast.Import | ast.ImportFrom, file: str) -> dict[str, str]:
    """The local name each alias of an import binds -> the absolute dotted path it stands for."""
    if isinstance(node, ast.Import):
        return {
            (alias.asname or alias.name.split(".")[0]): (alias.name if alias.asname else alias.name.split(".")[0])
            for alias in node.names
        }
    base = _absolute_module(file, node)
    return {(alias.asname or alias.name): f"{base}.{alias.name}" for alias in node.names if alias.name != "*"}


def _imported_modules(node: ast.Import | ast.ImportFrom, file: str) -> set[str]:
    """Every absolute module path an import statement names, a `from pkg import mod` form included."""
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    base = _absolute_module(file, node)
    return {base, *(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")}


def _forbidden_imports(tree: ast.AST, file: str, scope: str) -> set[ThinnessViolation]:
    return {
        ThinnessViolation(file, prefix, scope)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for module in _imported_modules(node, file)
        if (prefix := _forbidden_prefix(module))
    }


def _dotted(node: ast.expr) -> str | None:
    """The dotted text of a pure ``a.b.c`` name chain, None for any other expression."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _forbidden_uses(node: ast.AST, bound: dict[str, str], file: str, scope: str) -> set[ThinnessViolation]:
    """Names and attribute chains under `node` that `bound` (local name -> dotted path) resolves to a forbidden module."""
    found: set[ThinnessViolation] = set()
    for child in ast.walk(node):
        chain = _dotted(child) if isinstance(child, (ast.Name, ast.Attribute)) else None
        if not chain:
            continue
        root, _, rest = chain.partition(".")
        if root in bound and (prefix := _forbidden_prefix(f"{bound[root]}.{rest}" if rest else bound[root])):
            found.add(ThinnessViolation(file, prefix, scope))
    return found


def _module_level_nodes(tree: ast.Module) -> list[ast.stmt]:
    """Statements run when the module loads: the top level and the bodies of its ``if`` and ``try`` blocks."""
    found: list[ast.stmt] = []
    pending = list(tree.body)
    while pending:
        node = pending.pop()
        found.append(node)
        if isinstance(node, ast.If):
            pending.extend([*node.body, *node.orelse])
        elif isinstance(node, ast.Try):
            pending.extend([*node.body, *node.orelse, *node.finalbody, *(n for h in node.handlers for n in h.body)])
    return found


def _bindings(tree: ast.AST, file: str, *, module_level_only: bool = False) -> dict[str, str]:
    """Local name -> dotted path of every import under `tree` (only the ones run at load time when `module_level_only`)."""
    nodes = _module_level_nodes(tree) if module_level_only and isinstance(tree, ast.Module) else ast.walk(tree)
    bound: dict[str, str] = {}
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update(_import_targets(node, file))
    return bound


def whole_module_violations(source: str, file: str) -> set[ThinnessViolation]:
    """Forbidden modules `source` imports in any scope (relative and `from pkg import mod` forms too) or reaches by a name
    that an import binds to a package above one (``from archon_search import services`` then ``services.validators``)."""
    tree = ast.parse(source, filename=file)
    return _forbidden_imports(tree, file, "module") | _forbidden_uses(tree, _bindings(tree, file), file, "module")


def _find_function(tree: ast.AST, name: str, file: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    found = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    if len(found) != 1:
        raise LookupError(f"{file}: expected exactly one function named {name!r}, found {len(found)}: the scan would check nothing")
    return found[0]


def _tainted_helpers(
    tree: ast.Module, target: ast.AST, offends: Callable[[ast.FunctionDef | ast.AsyncFunctionDef], bool]
) -> set[str]:
    """Functions other than `target` and the ones enclosing it that `offends` directly or by calling another tainted
    function."""
    functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node is not target and target not in ast.walk(node)
    ]
    tainted = {node.name for node in functions if offends(node)}
    while grown := {
        node.name for node in functions if node.name not in tainted and tainted & {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    }:
        tainted |= grown
    return tainted


def function_body_violations(source: str, file: str, function: str) -> set[ThinnessViolation]:
    """Forbidden modules used inside the one function named `function`: names it uses that a module-level import or an
    import in its body binds to a forbidden module, forbidden imports written in its body, and calls to a helper that
    itself uses one (directly or through other helpers). Imports only the other functions use do not count."""
    tree = ast.parse(source, filename=file)
    target = _find_function(tree, function, file)
    scope = f"function {function}"
    module_bound = _bindings(tree, file, module_level_only=True)
    found = _forbidden_uses(target, {**module_bound, **_bindings(target, file)}, file, scope) | _forbidden_imports(target, file, scope)
    used_names = {node.id for node in ast.walk(target) if isinstance(node, ast.Name)}

    def offends(helper: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        # A helper is judged by the module imports plus its own (the old telemetry and validation wrappers).
        uses = _forbidden_uses(helper, {**module_bound, **_bindings(helper, file)}, file, helper.name)
        return bool(uses or _forbidden_imports(helper, file, helper.name))

    found |= {ThinnessViolation(file, f"helper {name}", scope) for name in sorted(_tainted_helpers(tree, target, offends) & used_names)}
    return found


def store_call_violations(source: str, file: str, function: str) -> set[ThinnessViolation]:
    """Job-store uses inside the one function named `function`: any name or attribute spelled like the store
    (:data:`_STORE_NAMES`) and any call of a module helper that takes it (:data:`_STORE_HELPERS`). The violation's module
    reads ``store <name>``. Names are matched whole, so ``JOB_STORE_NOT_CONFIGURED_DETAIL`` is not a store use."""
    target = _find_function(ast.parse(source, filename=file), function, file)
    scope = f"function {function}"
    return {ThinnessViolation(file, f"store {name}", scope) for name in sorted(_used_names(target) & (_STORE_NAMES | _STORE_HELPERS))}


def _used_names(target: ast.AST) -> set[str]:
    """Every name and attribute spelled under `target`."""
    return {node.id for node in ast.walk(target) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(target) if isinstance(node, ast.Attribute)
    }


_KEYS_BANNED_NAMES = _KEYS_STORE_NAMES | _KEYS_POLICY_NAMES


def _module_aliases(tree: ast.Module, file: str, banned: frozenset[str]) -> dict[str, str]:
    """Module-level local name -> the banned name it stands for: an import bound under another name
    (``from ...authz import can_manage_key as _c``), a plain assignment of a banned name or attribute chain
    (``_c = authz.can_manage_key``) and a string constant naming one (``_NAME = "key_store"``)."""
    aliases: dict[str, str] = {}
    for node in _module_level_nodes(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for local, path in _import_targets(node, file).items():
                if (last := path.rsplit(".", 1)[-1]) in banned:
                    aliases[local] = last
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            value = node.value
            named = value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else (_dotted(value) or "").rsplit(".", 1)[-1]
            if named in banned:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                aliases.update({t.id: named for t in targets if isinstance(t, ast.Name)})
    return aliases


def _own_name_strings(function: ast.FunctionDef | ast.AsyncFunctionDef, calls: frozenset[str]) -> set[ast.expr]:
    """The string constants spelling `function`'s own name that it passes to a call of one of `calls`."""
    return {
        arg
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in calls
        for arg in node.args
        if isinstance(arg, ast.Constant) and arg.value == function.name
    }


def banned_name_violations(
    source: str, file: str, function: str, banned: frozenset[str], kind: str, *, own_name_calls: frozenset[str] = frozenset()
) -> set[ThinnessViolation]:
    """`banned` names inside the one function named `function`: any name or attribute spelled like one, imported under it by
    the body, written as a string constant (``getattr(state, "key_store")``; a whole string or one dot-separated part of it),
    or reached through a module-level alias of one (:func:`_module_aliases`). The violation's module reads ``<kind> <name>``
    with the banned name, not the alias. Names are matched whole, so ``require_admin_dependency`` and ``KeyStoreError`` are
    not violations. With `own_name_calls`, the function's own name written as the string argument of a call to one of them is not
    a use."""
    tree = ast.parse(source, filename=file)
    target = _find_function(tree, function, file)
    scope = f"function {function}"
    aliases = _module_aliases(tree, file, banned)
    allowed = _own_name_strings(target, own_name_calls)
    return {ThinnessViolation(file, f"{kind} {name}", scope) for name in sorted(_banned_in(target, aliases, banned, allowed))}


def _banned_in(
    node: ast.AST, aliases: dict[str, str], banned: frozenset[str], allowed: set[ast.expr] | None = None
) -> set[str]:
    """The `banned` names used under `node`, read as :func:`banned_name_violations` describes; the string constants in
    `allowed` are not read."""
    used = _used_names(node) | {alias.name for child in ast.walk(node) if isinstance(child, ast.ImportFrom) for alias in child.names}
    named = {aliases[name] for name in used & aliases.keys()}
    named |= {
        part
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str) and (allowed is None or child not in allowed)
        for part in child.value.strip().split(".")
    }
    return (used | named) & banned


def service_name_violations(
    source: str, file: str, function: str, banned: frozenset[str], kind: str, *, own_name_calls: frozenset[str] = frozenset()
) -> set[ThinnessViolation]:
    """:func:`banned_name_violations` of `function`, and every helper it calls that uses a banned name (directly or through
    other helpers), bar what :data:`_SERVICE_HELPER_ALLOWED` grants. A helper reads ``<kind> helper X``."""
    tree = ast.parse(source, filename=file)
    target = _find_function(tree, function, file)
    aliases = _module_aliases(tree, file, banned)

    def offends(helper: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        used = _banned_in(helper, aliases, banned, _own_name_strings(helper, _OWN_NAME_CALLS | own_name_calls))
        return bool(used - _SERVICE_HELPER_ALLOWED.get(helper.name, frozenset()))

    helpers = _tainted_helpers(tree, target, offends) & _used_names(target)
    return banned_name_violations(source, file, function, banned, kind, own_name_calls=own_name_calls) | {
        ThinnessViolation(file, f"{kind} helper {name}", f"function {function}") for name in helpers
    }


def keys_name_violations(source: str, file: str, function: str) -> set[ThinnessViolation]:
    """Key-store and policy-function names inside the one function named `function` (S43), read as
    :func:`banned_name_violations` reads them."""
    return banned_name_violations(source, file, function, _KEYS_BANNED_NAMES, "keys")


def scan_adapters(root: Path = _REPO_ROOT) -> set[ThinnessViolation]:
    """The thinness violations of the scanned adapters under `root`; a missing adapter file or function raises."""
    found: set[ThinnessViolation] = set()
    for file in _WHOLE_MODULE_ADAPTERS:
        found |= whole_module_violations((root / file).read_text(encoding="utf-8"), file)
    mcp_source = (root / _MCP).read_text(encoding="utf-8")
    for tool in _MCP_SCANNED_TOOLS:
        found |= function_body_violations(mcp_source, _MCP, tool)
    for tool in _STORE_CALL_MCP_TOOLS:
        found |= store_call_violations(mcp_source, _MCP, tool)
    routes_source = (root / _ROUTES_JOBS).read_text(encoding="utf-8")
    for handler in _STORE_CALL_ROUTE_HANDLERS:
        found |= store_call_violations(routes_source, _ROUTES_JOBS, handler)
    for tool in _KEYS_FUNCTIONS:
        found |= keys_name_violations(mcp_source, _MCP, tool)
    keys_route_source = (root / _ROUTES_KEYS).read_text(encoding="utf-8")
    for handler in _KEYS_FUNCTIONS:
        found |= keys_name_violations(keys_route_source, _ROUTES_KEYS, handler)
    collections_route_source = (root / _ROUTES_COLLECTIONS).read_text(encoding="utf-8")
    for source, file in ((mcp_source, _MCP), (collections_route_source, _ROUTES_COLLECTIONS)):
        found |= service_name_violations(source, file, _LIST_FUNCTION, _LIST_BANNED_NAMES, "list")
    found |= service_name_violations(
        mcp_source, _MCP, _DETAIL_MCP_TOOL, _DETAIL_BANNED_NAMES, "detail", own_name_calls=_OWN_NAME_CALLS
    )
    found |= service_name_violations(collections_route_source, _ROUTES_COLLECTIONS, _DETAIL_ROUTE_HANDLER, _DETAIL_BANNED_NAMES, "detail")
    found |= service_name_violations(collections_route_source, _ROUTES_COLLECTIONS, _UPDATE_ROUTE_HANDLER, _UPDATE_BANNED_NAMES, "update")
    found |= service_name_violations(mcp_source, _MCP, _UPDATE_MCP_TOOL, _UPDATE_BANNED_NAMES, "update")
    for source, file, function in (
        (mcp_source, _MCP, _DOCUMENTS_MCP_TOOL),
        (collections_route_source, _ROUTES_COLLECTIONS, _DOCUMENTS_ROUTE_HANDLER),
    ):
        found |= service_name_violations(
            source, file, function, _DOCUMENT_BANNED_NAMES, "documents", own_name_calls=_OWN_NAME_CALLS
        )
    for source, file, function in (
        (mcp_source, _MCP, _DELETE_MCP_TOOL),
        (collections_route_source, _ROUTES_COLLECTIONS, _DELETE_ROUTE_HANDLER),
    ):
        found |= service_name_violations(
            source, file, function, _DELETE_BANNED_NAMES, "documents", own_name_calls=_OWN_NAME_CALLS
        )
    for source, file, function in (
        (mcp_source, _MCP, _REMOVE_MCP_TOOL),
        (collections_route_source, _ROUTES_COLLECTIONS, _REMOVE_ROUTE_HANDLER),
    ):
        found |= service_name_violations(source, file, function, _REMOVE_BANNED_NAMES, "remove")
    for source, file, function in (
        *((mcp_source, _MCP, tool) for tool in _INGEST_MCP_TOOLS),
        (routes_source, _ROUTES_JOBS, _INGEST_ROUTE_HANDLER),
    ):
        found |= service_name_violations(
            source, file, function, _INGEST_BANNED_NAMES, "ingest", own_name_calls=_INGEST_OWN_NAME_CALLS
        )
    for source, file, function in (
        (mcp_source, _MCP, _ADD_MCP_TOOL),
        (collections_route_source, _ROUTES_COLLECTIONS, _ADD_ROUTE_HANDLER),
    ):
        found |= service_name_violations(source, file, function, _ADD_BANNED_NAMES, "add")
    for source, file in ((mcp_source, _MCP), (collections_route_source, _ROUTES_COLLECTIONS)):
        found |= service_name_violations(source, file, _REFRESH_ADAPTER, _REFRESH_BANNED_NAMES, "refresh")
        found |= service_name_violations(source, file, _REINDEX_ADAPTER, _REINDEX_BANNED_NAMES, "reindex")
    found |= service_name_violations(
        mcp_source, _MCP, _EXPIRING_MCP_TOOL, _EXPIRING_BANNED_NAMES, "documents", own_name_calls=_OWN_NAME_CALLS
    )
    found |= service_name_violations(
        collections_route_source, _ROUTES_COLLECTIONS, _EXPIRING_ROUTE_HANDLER, _EXPIRING_BANNED_NAMES, "documents"
    )
    return found


# The jobs route handlers as the scan wants to find them, beside the task helpers that keep their store writes.
_ROUTES_JOBS_HANDLERS = """\


async def resume_job(job_id, request):
    return render(service.resume(job_id))


async def delete_job(job_id, request, response):
    return render(service.cancel(job_id))


def _ingest_task(job_store, job_id):
    job_store.update(job_id, status="DONE")


async def _reindex_task(job_store, job_id):
    persist_job_status(job_store, job_id, "DONE")
"""


_ROUTES_KEYS_HEADER = """\
from archon_search.services.authz import FOREIGN_NAMESPACE_DETAIL

_ERROR_403_KEY_SCOPE = {403: {"description": FOREIGN_NAMESPACE_DETAIL}}


def _helper(request):
    # Outside the four handlers: the same names are allowed here.
    return request.app.state.key_store, can_manage_key, require_admin
"""
_ROUTES_KEYS_HANDLER_SOURCES = {
    "create_key": (
        '@router.post("/keys", responses=_ERROR_403_KEY_SCOPE)\n'
        "async def create_key(body, request):\n"
        "    caller = caller_identity(request)\n"
        "    return render_key_create_outcome(await service.create(body, caller))\n"
    ),
    "list_keys": (
        '@router.get("/keys")\n'
        "async def list_keys(request):\n"
        "    caller = caller_identity(request)\n"
        "    return render_key_list_outcome(await service.list(None, caller))\n"
    ),
    "revoke_key": (
        '@router.delete("/keys/{key_id}")\n'
        "async def revoke_key(key_id, request):\n"
        "    caller = caller_identity(request)\n"
        "    return render_key_revoke_outcome(await service.revoke(key_id, caller))\n"
    ),
    "rotate_key": (
        '@router.post("/keys/rotate", dependencies=[Depends(require_admin_dependency)])\n'
        "async def rotate_key(body, request):\n"
        "    caller = caller_identity(request)\n"
        "    return render_key_rotate_outcome(await service.rotate(body, caller))\n"
    ),
}
_MCP_KEY_TOOLS_HEADER = """\
def _build_keys_service():
    # Outside the four tool bodies: the same names are allowed here.
    return build_keys_service(key_store, can_manage_key)


def _register_key_tools(app):
"""
_MCP_KEY_TOOL_SOURCES = {
    "create_key": (
        "    @app.tool()\n"
        "    async def create_key(namespace):\n"
        "        identity = _get_request_identity()\n"
        "        return render_key_create_outcome(await _build_keys_service().create(namespace, identity))\n"
    ),
    "list_keys": (
        "    @app.tool()\n"
        "    async def list_keys(status):\n"
        "        identity = _get_request_identity()\n"
        "        return render_key_list_outcome(await _build_keys_service().list(status, identity))\n"
    ),
    "revoke_key": (
        "    @app.tool()\n"
        "    async def revoke_key(key_id):\n"
        "        identity = _get_request_identity()\n"
        "        return render_key_revoke_outcome(await _build_keys_service().revoke(key_id, identity))\n"
    ),
    "rotate_key": (
        "    @app.tool()\n"
        "    async def rotate_key(grace_seconds):\n"
        "        identity = _get_request_identity()\n"
        "        return render_key_rotate_outcome(await _build_keys_service().rotate(grace_seconds, identity))\n"
    ),
}


def _keys_routes_source(omit: str | None = None) -> str:
    """The clean ``routes_keys.py``: the four handlers beside a helper that holds the names the scan bans inside them."""
    handlers = (source for name, source in _ROUTES_KEYS_HANDLER_SOURCES.items() if name != omit)
    return _ROUTES_KEYS_HEADER + "".join(f"\n\n{source}" for source in handlers)


def _keys_tools_source(omit: str | None = None) -> str:
    """The clean key tools of ``mcp.py``: the four tool bodies beside a helper that holds the names the scan bans inside them."""
    tools = (source for name, source in _MCP_KEY_TOOL_SOURCES.items() if name != omit)
    return _MCP_KEY_TOOLS_HEADER + "\n".join(tools)


def _inject(source: str, function: str, statement: str) -> str:
    """`source` with `statement` as the first line of the body of the one single-line-signature function `function`."""
    lines = source.splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines) if line.lstrip().startswith(f"async def {function}("))
    indent = lines[index][: len(lines[index]) - len(lines[index].lstrip())] + "    "
    lines.insert(index + 1, f"{indent}{statement}\n")
    return "".join(lines)


# Beside each clean list body: a helper it does not call that holds the names the scan bans (allowed there).
_UNCALLED_LIST_HELPER = """\
def _detail(store):
    return store.count_chunks, store.state_store, is_visible, DEFAULT_NAMESPACE, "default"
"""
_CLEAN_LIST_ROUTE = _UNCALLED_LIST_HELPER + """\
@router.get("/")
async def list_collections(request):
    outcome = await service.list(caller_identity(request))
    return [render_collection_summary(record) for record in outcome.items]
"""
_CLEAN_LIST_TOOL = _UNCALLED_LIST_HELPER + """\
def _shared_collections_service():
    return build_collections_service(pipeline.store, config, state_store, job_store=job_store)


@app.tool()
async def list_collections():
    outcome = await _shared_collections_service().list(_get_request_identity())
    return [render_collection_summary(record) for record in outcome.items]
"""


_CLEAN_DETAIL_ROUTE = """\
@router.get("/{name}")
async def get_collection_info(name, request):
    record = await service.detail(caller_identity(request), name)
    return render_collection_detail(record)
"""
_CLEAN_DETAIL_TOOL = """\
@app.tool()
async def get_collection_meta(name):
    record = await _shared_collections_service().detail(_get_request_identity(), name)
    if record is None:
        return _schema_error("get_collection_meta")
    return render_collection_detail(record)
"""


_CLEAN_UPDATE_ROUTE = """\
@router.patch("/{name}")
async def patch_collection(name, body, request):
    record = await service.update(CollectionUpdateCommand(collection=name), caller_identity(request))
    return render_collection_detail(record)
"""


_CLEAN_UPDATE_TOOL = """\
@app.tool()
async def update_collection(collection_name, embedding_model=None):
    command = CollectionUpdateCommand(collection=collection_name, embedding_model=embedding_model)
    record = await _shared_collections_service().update(command, _get_request_identity())
    return _render_detail(record, "update_collection")
"""


_CLEAN_DOCUMENTS_ROUTE = """\
@router.get("/{name}/documents")
async def list_collection_documents(name, request):
    outcome = await service.list(name, caller_identity(request))
    return render_documents_list_outcome(outcome)
"""
_CLEAN_DOCUMENTS_TOOL = """\
def _shared_documents_service():
    return build_documents_service(pipeline.store, config, pipeline=pipeline)


@app.tool()
async def list_documents(collection):
    outcome = await _shared_documents_service().list(collection, _get_request_identity())
    if outcome is None:
        return _schema_error("list_documents")
    return render_documents_list_outcome(outcome)
"""


_CLEAN_DELETE_TOOL = """\
@app.tool()
async def delete_document(collection, doc_id):
    outcome = await _shared_documents_service().delete(collection, doc_id, _get_request_identity())
    if outcome is None:
        return _schema_error("delete_document")
    return DocumentDeleteResponse(deleted=outcome.deleted)
"""


_CLEAN_DELETE_ROUTE = """\
@router.delete("/{name}/documents/{doc_id}")
async def delete_collection_document(name, doc_id, request):
    outcome = await service.delete(name, doc_id, caller_identity(request))
    return DocumentDeleteResponse(deleted=outcome.deleted)
"""


_CLEAN_REMOVE_TOOL = """\
@app.tool()
async def delete_collection(collection):
    service = build_collection_registry_service_from_state(app_state)
    return await service.delete(collection, _get_request_identity())
"""


_CLEAN_REMOVE_ROUTE = """\
@router.delete("/{name}")
async def remove_collection(name, request):
    service = build_collection_registry_service_from_state(request.app.state)
    return await service.delete(name, caller_identity(request))
"""


_CLEAN_ADD_TOOL = """\
@app.tool()
async def add_collection(path):
    service = build_collection_registry_service_from_state(app_state)
    return await service.add(path, _get_request_identity())
"""


_CLEAN_ADD_ROUTE = """\
@router.post("/")
async def add_collection(body, request):
    service = build_collection_registry_service_from_state(request.app.state)
    return await service.add(body, caller_identity(request))
"""


_CLEAN_REFRESH_TOOL = """\
@app.tool()
async def reindex_metadata(collection):
    service = build_reindex_service_from_state(app_state)
    return await service.reindex_metadata(collection, _get_request_identity())
"""


_CLEAN_REFRESH_ROUTE = """\
@router.post("/{name}/reindex-metadata")
async def reindex_metadata(name, request):
    service = build_reindex_service_from_state(request.app.state)
    return await service.reindex_metadata(name, caller_identity(request))
"""


_CLEAN_REINDEX_TOOL = """\
@app.tool()
async def reindex_collection(collection):
    service = build_reindex_service_from_state(app_state)
    return await service.reindex(collection, _get_request_identity())
"""


_CLEAN_REINDEX_ROUTE = """\
@router.post("/{name}/reindex")
async def reindex_collection(name, request):
    service = build_reindex_service_from_state(request.app.state)
    return await service.reindex(name, caller_identity(request))
"""


_CLEAN_EXPIRING_ROUTE = """\
@router.get("/{name}/expiring")
async def list_expiring_documents(name, request):
    outcome = await service.list_expiring(name, caller_identity(request))
    return render_documents_expiring_outcome(outcome)
"""
_CLEAN_EXPIRING_TOOL = """\
@app.tool()
async def list_expiring_documents(collection):
    outcome = await _shared_documents_service().list_expiring(collection, _get_request_identity())
    if outcome is None:
        return _schema_error("list_expiring_documents")
    return render_documents_expiring_outcome(outcome)
"""


_CLEAN_INGEST_TOOLS = """\
async def _ingest(tool, command):
    return await build_ingest_service_from_state(app_state).ingest(command)

async def ingest_file(path):
    return await _ingest("ingest_file", path)

async def ingest_directory(path):
    return await _ingest("ingest_directory", path)

async def ingest_documents(documents):
    return await _ingest("ingest_documents", documents)
"""

_CLEAN_INGEST_ROUTE = """\
async def ingest(body, request):
    return await build_ingest_service_from_state(request.app.state).submit(body)
"""


def _make_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    """A tree of the scanned adapters; the jobs route, the key route and tools, the two list bodies, the two detail
    bodies, the patch body, the two document list, two document delete and two expiring list bodies, the two collection
    delete and two collection add bodies, the two metadata reindex and two reindex bodies, and the ingest route and three ingest tools get their clean handlers unless the given source defines its own."""
    root = Path(tempfile.mkdtemp(dir=tmp_path))
    for relative in (*_WHOLE_MODULE_ADAPTERS, _MCP, _ROUTES_KEYS, _ROUTES_COLLECTIONS):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        source = files.get(relative, "")
        if relative == _ROUTES_JOBS and not any(f"def {handler}" in source for handler in _STORE_CALL_ROUTE_HANDLERS):
            source += _ROUTES_JOBS_HANDLERS
        if relative == _ROUTES_JOBS and "def ingest(" not in source:
            source += f"\n\n{_CLEAN_INGEST_ROUTE}"
        if relative == _MCP and "def ingest_documents(" not in source:
            source += f"\n\n{_CLEAN_INGEST_TOOLS}"
        if relative == _MCP and not any(f"def {tool}" in source for tool in _KEYS_FUNCTIONS):
            source += f"\n\n{_keys_tools_source()}"
        if relative == _ROUTES_KEYS and not source:
            source = _keys_routes_source()
        if relative == _MCP and "def list_collections(" not in source:
            source += f"\n\n{_CLEAN_LIST_TOOL}"
        if relative == _ROUTES_COLLECTIONS and "def list_collections(" not in source:
            source += f"\n\n{_CLEAN_LIST_ROUTE}"
        if relative == _MCP and "def get_collection_meta(" not in source:
            source += f"\n\n{_CLEAN_DETAIL_TOOL}"
        if relative == _ROUTES_COLLECTIONS and "def get_collection_info(" not in source:
            source += f"\n\n{_CLEAN_DETAIL_ROUTE}"
        if relative == _ROUTES_COLLECTIONS and "def patch_collection(" not in source:
            source += f"\n\n{_CLEAN_UPDATE_ROUTE}"
        if relative == _MCP and "def update_collection(" not in source:
            source += f"\n\n{_CLEAN_UPDATE_TOOL}"
        if relative == _MCP and "def list_documents(" not in source:
            source += f"\n\n{_CLEAN_DOCUMENTS_TOOL}"
        if relative == _MCP and "def list_expiring_documents(" not in source:
            source += f"\n\n{_CLEAN_EXPIRING_TOOL}"
        if relative == _MCP and "def delete_document(" not in source:
            source += f"\n\n{_CLEAN_DELETE_TOOL}"
        if relative == _ROUTES_COLLECTIONS and "def list_collection_documents(" not in source:
            source += f"\n\n{_CLEAN_DOCUMENTS_ROUTE}"
        if relative == _ROUTES_COLLECTIONS and "def delete_collection_document(" not in source:
            source += f"\n\n{_CLEAN_DELETE_ROUTE}"
        if relative == _ROUTES_COLLECTIONS and "def list_expiring_documents(" not in source:
            source += f"\n\n{_CLEAN_EXPIRING_ROUTE}"
        if relative == _MCP and "def delete_collection(" not in source:
            source += f"\n\n{_CLEAN_REMOVE_TOOL}"
        if relative == _ROUTES_COLLECTIONS and "def remove_collection(" not in source:
            source += f"\n\n{_CLEAN_REMOVE_ROUTE}"
        if relative == _MCP and "def add_collection(" not in source:
            source += f"\n\n{_CLEAN_ADD_TOOL}"
        if relative == _ROUTES_COLLECTIONS and "def add_collection(" not in source:
            source += f"\n\n{_CLEAN_ADD_ROUTE}"
        if relative == _MCP and "def reindex_metadata(" not in source:
            source += f"\n\n{_CLEAN_REFRESH_TOOL}"
        if relative == _ROUTES_COLLECTIONS and "def reindex_metadata(" not in source:
            source += f"\n\n{_CLEAN_REFRESH_ROUTE}"
        if relative == _MCP and "def reindex_collection(" not in source:
            source += f"\n\n{_CLEAN_REINDEX_TOOL}"
        if relative == _ROUTES_COLLECTIONS and "def reindex_collection(" not in source:
            source += f"\n\n{_CLEAN_REINDEX_ROUTE}"
        path.write_text(source, encoding="utf-8")
    return root


_MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN = """\
from archon_search.services.request_hyde import RequestHyDE
from archon_search.services.search_budget import SearchBudget
from archon_search.services.validators import validate_top_k
from archon_search.telemetry.entry import TelemetryEntry


def create_app():
    @app.tool()
    async def search(query):
        return await service.search(query)

    @app.tool()
    async def search_with_context(query):
        return await service.search_with_context(query)

    @app.tool()
    async def explain(query):
        return await service.explain(query)

    @app.tool()
    async def route(query):
        return await service.route(query)

    @app.tool()
    async def list_jobs(query):
        return await service.list_jobs(query)

    @app.tool()
    async def get_job(query):
        return await service.get_job(query)

    @app.tool()
    async def resume_job(query):
        return await service.resume(query)

    @app.tool()
    async def cancel_job(query):
        return await service.cancel(query)

    @app.tool()
    async def import_collection(query):
        job_store.create_import(query)
        hyde = RequestHyDE()
        budget = SearchBudget()
        validate_top_k(1)
        return TelemetryEntry, hyde, budget
"""


def test_adapters_import_no_forbidden_module_in_scope() -> None:
    assert scan_adapters() == set()


def test_thinness_scan_fails_on_a_forbidden_import_in_a_scoped_body(tmp_path: Path) -> None:
    source = _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN.replace(
        "return await service.search(query)", "return RequestHyDE(), await service.search(query)"
    )
    found = scan_adapters(_make_tree(tmp_path, {_MCP: source}))
    assert found == {ThinnessViolation(_MCP, f"{_PKG}.services.request_hyde", "function search")}


def test_thinness_scan_ignores_imports_used_by_other_mcp_tools(tmp_path: Path) -> None:
    assert scan_adapters(_make_tree(tmp_path, {_MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN})) == set()


def test_thinness_scan_flags_a_forbidden_import_in_the_swc_route_and_the_swc_tool_body(tmp_path: Path) -> None:
    route = "from archon_search.services.validators import validate_top_k\n"
    tool = _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN.replace(
        "return await service.search_with_context(query)", "return SearchBudget(), await service.search_with_context(query)"
    )
    found = scan_adapters(_make_tree(tmp_path, {_ROUTES_SEARCH_WITH_CONTEXT: route, _MCP: tool}))
    assert found == {
        ThinnessViolation(_ROUTES_SEARCH_WITH_CONTEXT, f"{_PKG}.services.validators", "module"),
        ThinnessViolation(_MCP, f"{_PKG}.services.search_budget", "function search_with_context"),
    }


def test_thinness_scan_flags_a_forbidden_import_in_the_explain_tool_body(tmp_path: Path) -> None:
    tool = _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN.replace(
        "return await service.explain(query)", "return TelemetryEntry, await service.explain(query)"
    )
    found = scan_adapters(_make_tree(tmp_path, {_MCP: tool}))
    assert found == {ThinnessViolation(_MCP, f"{_PKG}.telemetry.entry", "function explain")}


def test_thinness_scan_flags_a_forbidden_import_in_the_route_tool_body(tmp_path: Path) -> None:
    tool = _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN.replace(
        "return await service.route(query)", "return TelemetryEntry, await service.route(query)"
    )
    found = scan_adapters(_make_tree(tmp_path, {_MCP: tool}))
    assert found == {ThinnessViolation(_MCP, f"{_PKG}.telemetry.entry", "function route")}


def test_thinness_scan_flags_the_swc_tool_calling_a_helper_that_uses_a_forbidden_module(tmp_path: Path) -> None:
    source = (
        "from archon_search.services.validators import validate_top_k\n\n\n"
        "def _check(q):\n    return validate_top_k(q)\n\n\n"
        "def create_app():\n    async def search(q):\n        return q\n\n"
        "    async def search_with_context(q):\n        return _check(q)\n\n"
        "    async def explain(q):\n        return q\n\n"
        "    async def route(q):\n        return q\n\n"
        "    async def list_jobs(q):\n        return q\n\n"
        "    async def get_job(q):\n        return q\n\n"
        "    async def resume_job(q):\n        return q\n\n"
        "    async def cancel_job(q):\n        return q\n"
    )
    found = scan_adapters(_make_tree(tmp_path, {_MCP: source}))
    assert found == {ThinnessViolation(_MCP, "helper _check", "function search_with_context")}


@pytest.mark.parametrize("file", _WHOLE_MODULE_ADAPTERS)
@pytest.mark.parametrize(
    ("statement", "module"),
    [
        ("from archon_search.services.validators import validate_top_k", "services.validators"),
        ("from archon_search.services import search_budget", "services.search_budget"),
        ("from ..services.request_hyde import RequestHyDE", "services.request_hyde"),
        ("from archon_search.telemetry import entry", "telemetry.entry"),
        ("from archon_search.telemetry import TelemetryEntry", "telemetry.entry"),
        ("from archon_search import telemetry\ntelemetry.FilterFlags", "telemetry.entry"),
        ("import archon_search.telemetry.entry as e", "telemetry.entry"),
        ("from archon_search import services\nservices.validators.validate_top_k(1)", "services.validators"),
    ],
)
def test_thinness_scan_fails_on_a_forbidden_import_anywhere_in_a_whole_module_adapter(
    tmp_path: Path, file: str, statement: str, module: str
) -> None:
    for source in (f"{statement}\n", f"def f():\n{textwrap.indent(statement, '    ')}\n"):
        found = scan_adapters(_make_tree(tmp_path, {file: source, _MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}))
        assert {violation.module for violation in found} == {f"{_PKG}.{module}"}
        assert {violation.file for violation in found} == {file}


@pytest.mark.parametrize(
    ("header", "use", "module"),
    [
        ("import archon_search.services.validators as v", "v.validate_top_k(1)", "services.validators"),
        ("import archon_search.services.validators", "archon_search.services.validators.validate_top_k(1)", "services.validators"),
        ("from archon_search.services import validators", "validators.validate_top_k(1)", "services.validators"),
        ("from archon_search.telemetry.entry import TelemetryEntry as T", "T()", "telemetry.entry"),
        ("from archon_search.telemetry import TelemetryEntry", "TelemetryEntry()", "telemetry.entry"),
    ],
)
def test_thinness_scan_resolves_aliases_and_attribute_chains_in_the_search_tool(header: str, use: str, module: str) -> None:
    source = f"{header}\n\n\ndef create_app():\n    async def search(q):\n        {use}\n"
    assert function_body_violations(source, _MCP, "search") == {ThinnessViolation(_MCP, f"{_PKG}.{module}", "function search")}


def test_thinness_scan_flags_search_calling_a_module_level_helper_that_uses_a_forbidden_module() -> None:
    source = (
        "from archon_search.telemetry.entry import TelemetryEntry\n\n\n"
        "def _enqueue_internal_error():\n    return TelemetryEntry()\n\n\n"
        "def create_app():\n    async def search(q):\n        _enqueue_internal_error()\n\n"
        "    async def explain(q):\n        _enqueue_internal_error()\n\n"
        "    async def ingest_file(q):\n        return q\n"
    )
    assert function_body_violations(source, _MCP, "search") == {ThinnessViolation(_MCP, "helper _enqueue_internal_error", "function search")}
    assert function_body_violations(source, _MCP, "explain") == {ThinnessViolation(_MCP, "helper _enqueue_internal_error", "function explain")}
    assert function_body_violations(source, _MCP, "ingest_file") == set()


def test_thinness_scan_follows_nested_and_transitive_helpers_and_module_level_try_imports() -> None:
    source = (
        "try:\n    from archon_search.telemetry.entry import TelemetryEntry\nexcept ImportError:\n    TelemetryEntry = None\n\n\n"
        "def create_app():\n    def _leaf():\n        return TelemetryEntry()\n\n    def _middle():\n        return _leaf()\n\n"
        "    async def search(q):\n        _middle()\n"
    )
    assert function_body_violations(source, _MCP, "search") == {ThinnessViolation(_MCP, "helper _middle", "function search")}


def test_thinness_scan_ignores_a_helper_that_uses_an_allowed_module() -> None:
    source = (
        "from archon_search.telemetry import TelemetryReader\n\n\n"
        "def _reader():\n    return TelemetryReader()\n\n\ndef create_app():\n    async def search(q):\n        _reader()\n"
    )
    assert function_body_violations(source, _MCP, "search") == set()


def test_the_telemetry_package_reexports_the_entry_factories_the_scan_treats_as_forbidden() -> None:
    assert {"TelemetryEntry", "FilterFlags"} <= _telemetry_reexports()


def test_thinness_scan_flags_an_import_written_inside_the_search_tool_body() -> None:
    source = "def create_app():\n    async def search(q):\n        from archon_search.services.search_budget import SearchBudget\n"
    assert function_body_violations(source, _MCP, "search") == {
        ThinnessViolation(_MCP, f"{_PKG}.services.search_budget", "function search")
    }


def test_thinness_scan_ignores_a_name_the_body_never_uses_and_an_unrelated_module() -> None:
    source = (
        "import archon_search.services.container as c\nfrom archon_search.services.validators import x\n\n\n"
        "def other():\n    return x\n\n\ndef search(q):\n    return c.build(q)\n"
    )
    assert function_body_violations(source, _MCP, "search") == set()


@pytest.mark.parametrize("source", ["", "def search(q): ...\n\n\ndef other():\n    def search(q): ...\n"])
def test_thinness_scan_refuses_a_file_without_exactly_one_search_tool(source: str) -> None:
    with pytest.raises(LookupError, match="exactly one function named 'search'"):
        function_body_violations(source, _MCP, "search")


def test_thinness_scan_refuses_a_tree_without_an_adapter_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        scan_adapters(Path(tempfile.mkdtemp(dir=tmp_path)))


def test_thinness_scan_refuses_an_mcp_module_without_the_search_with_context_tool(tmp_path: Path) -> None:
    source = "def create_app():\n    async def search(q):\n        return q\n"
    with pytest.raises(LookupError, match="exactly one function named 'search_with_context'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


def test_thinness_scan_refuses_an_mcp_module_without_the_explain_tool(tmp_path: Path) -> None:
    source = (
        "def create_app():\n    async def search(q):\n        return q\n\n"
        "    async def search_with_context(q):\n        return q\n"
    )
    with pytest.raises(LookupError, match="exactly one function named 'explain'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


def test_thinness_scan_refuses_an_mcp_module_without_the_route_tool(tmp_path: Path) -> None:
    source = (
        "def create_app():\n    async def search(q):\n        return q\n\n"
        "    async def search_with_context(q):\n        return q\n\n"
        "    async def explain(q):\n        return q\n"
    )
    with pytest.raises(LookupError, match="exactly one function named 'route'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


_FOUR_SEARCH_TOOLS = (
    "def create_app():\n    async def search(q):\n        return q\n\n"
    "    async def search_with_context(q):\n        return q\n\n"
    "    async def explain(q):\n        return q\n\n"
    "    async def route(q):\n        return q\n"
)


def test_thinness_scan_refuses_an_mcp_module_without_the_list_jobs_tool(tmp_path: Path) -> None:
    with pytest.raises(LookupError, match="exactly one function named 'list_jobs'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: _FOUR_SEARCH_TOOLS}))


def test_thinness_scan_refuses_an_mcp_module_without_the_get_job_tool(tmp_path: Path) -> None:
    source = f"{_FOUR_SEARCH_TOOLS}\n    async def list_jobs(q):\n        return q\n"
    with pytest.raises(LookupError, match="exactly one function named 'get_job'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


def test_thinness_scan_refuses_an_mcp_module_without_the_resume_job_tool(tmp_path: Path) -> None:
    source = f"{_FOUR_SEARCH_TOOLS}\n    async def list_jobs(q):\n        return q\n\n    async def get_job(q):\n        return q\n"
    with pytest.raises(LookupError, match="exactly one function named 'resume_job'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


def test_thinness_scan_refuses_an_mcp_module_without_the_cancel_job_tool(tmp_path: Path) -> None:
    source = (
        f"{_FOUR_SEARCH_TOOLS}\n    async def list_jobs(q):\n        return q\n\n    async def get_job(q):\n        return q\n\n"
        "    async def resume_job(q):\n        return q\n"
    )
    with pytest.raises(LookupError, match="exactly one function named 'cancel_job'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


@pytest.mark.parametrize("handler", _STORE_CALL_ROUTE_HANDLERS)
def test_thinness_scan_refuses_a_jobs_route_without_the_resume_or_delete_handler(tmp_path: Path, handler: str) -> None:
    other = next(name for name in _STORE_CALL_ROUTE_HANDLERS if name != handler)
    route = f"async def {other}(job_id, request):\n    return job_id\n"
    with pytest.raises(LookupError, match=f"exactly one function named '{handler}'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN, _ROUTES_JOBS: route}))


def test_thinness_scan_raises_filenotfound_for_a_missing_routes_jobs(tmp_path: Path) -> None:
    root = _make_tree(tmp_path, {_MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN})
    (root / _ROUTES_JOBS).unlink()
    with pytest.raises(FileNotFoundError, match="routes_jobs.py"):
        scan_adapters(root)


def test_thinness_scan_flags_a_forbidden_import_in_routes_jobs_or_in_a_tool_body_and_a_tainted_helper(tmp_path: Path) -> None:
    route = "from archon_search.services.validators import validate_top_k\n"
    tool = _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN.replace(
        "return await service.list_jobs(query)", "return SearchBudget(), await service.list_jobs(query)"
    ).replace("return await service.get_job(query)", "return _check(query)")
    tool = "def _check(q):\n    return validate_top_k(q)\n\n\n" + tool
    found = scan_adapters(_make_tree(tmp_path, {_ROUTES_JOBS: route, _MCP: tool}))
    assert found == {
        ThinnessViolation(_ROUTES_JOBS, f"{_PKG}.services.validators", "module"),
        ThinnessViolation(_MCP, f"{_PKG}.services.search_budget", "function list_jobs"),
        ThinnessViolation(_MCP, "helper _check", "function get_job"),
    }


@pytest.mark.parametrize("handler", _STORE_CALL_ROUTE_HANDLERS)
@pytest.mark.parametrize(
    ("call", "reference"),
    [
        ("request.app.state.job_store.get(job_id)", "job_store"),
        ("job_store.update(job_id, status='QUEUED')", "job_store"),
        ("self._job_store.transition(job_id)", "_job_store"),
        ("persist_job_status(job_store, job_id, 'QUEUED')", "persist_job_status"),
        ("finish_requested_cancel(request.app.state.job_store, job_id)", "finish_requested_cancel"),
    ],
)
def test_scan_flags_a_store_call_in_the_resume_or_delete_handler_body(
    tmp_path: Path, handler: str, call: str, reference: str
) -> None:
    route = _ROUTES_JOBS_HANDLERS.replace(
        "service.resume(job_id)" if handler == "resume_job" else "service.cancel(job_id)", call
    )
    found = scan_adapters(_make_tree(tmp_path, {_ROUTES_JOBS: route, _MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}))
    assert ThinnessViolation(_ROUTES_JOBS, f"store {reference}", f"function {handler}") in found
    assert {violation.scope for violation in found} == {f"function {handler}"}
    assert all(violation.file == _ROUTES_JOBS for violation in found)


@pytest.mark.parametrize("tool", _STORE_CALL_MCP_TOOLS)
def test_scan_flags_a_store_call_in_a_new_mcp_tool_body(tmp_path: Path, tool: str) -> None:
    call = "service.resume(query)" if tool == "resume_job" else "service.cancel(query)"
    source = _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN.replace(f"return await {call}", "return job_store.get(query)")
    assert source != _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN
    found = scan_adapters(_make_tree(tmp_path, {_MCP: source}))
    assert found == {ThinnessViolation(_MCP, "store job_store", f"function {tool}")}


def test_scan_ignores_store_writes_outside_the_four_bodies(tmp_path: Path) -> None:
    # The route module keeps the maintenance retry, the MCP module keeps `ingest_file`: all write the store.
    tree = _make_tree(tmp_path, {_MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN})
    assert "job_store.update" in (tree / _ROUTES_JOBS).read_text(encoding="utf-8")
    assert "job_store.create_import" in (tree / _MCP).read_text(encoding="utf-8")
    assert scan_adapters(tree) == set()


def test_store_call_scan_matches_whole_names_only() -> None:
    source = "def resume_job(job_id):\n    return JOB_STORE_NOT_CONFIGURED_DETAIL, my_job_store_name, service.job_store_ready\n"
    assert store_call_violations(source, _ROUTES_JOBS, "resume_job") == set()


def test_store_call_scan_ignores_the_store_in_the_other_functions_of_the_module() -> None:
    source = "def other(job_store):\n    return job_store.get(1)\n\n\ndef resume_job(job_id):\n    return service.resume(job_id)\n"
    assert store_call_violations(source, _ROUTES_JOBS, "resume_job") == set()


def test_store_call_scan_refuses_a_source_without_exactly_one_such_function() -> None:
    with pytest.raises(LookupError, match="exactly one function named 'resume_job'"):
        store_call_violations("def other(): ...\n", _ROUTES_JOBS, "resume_job")


_KEYS_SITES = {"route": (_ROUTES_KEYS, _keys_routes_source), "tool": (_MCP, _keys_tools_source)}


def _keys_tree_with_use(tmp_path: Path, site: str, function: str, statement: str, preamble: str = "") -> tuple[Path, str]:
    """A clean tree whose `site` (the key route module or the MCP key tools) has `statement` in the body of `function` and
    `preamble` (module-level lines) ahead of the site's source."""
    file, clean_source = _KEYS_SITES[site]
    source = preamble + _inject(clean_source(), function, statement)
    if site == "route":
        files = {_ROUTES_KEYS: source, _MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}
    else:
        files = {_MCP: f"{_MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}\n\n{source}"}
    return _make_tree(tmp_path, files), file


def test_the_clean_keys_fixtures_hold_the_allowed_names_and_the_banned_names_outside_the_bodies() -> None:
    routes, tools = _keys_routes_source(), _keys_tools_source()
    assert "require_admin_dependency" in routes
    assert "FOREIGN_NAMESPACE_DETAIL" in routes
    assert "_get_request_identity" in tools
    for name in ("key_store", "can_manage_key"):
        assert name in routes + tools


def test_scan_ignores_the_identity_helper_and_the_kept_require_admin_dependency_of_the_rotate_route(tmp_path: Path) -> None:
    # The kept hook sits in the rotate route's decorator, `FOREIGN_NAMESPACE_DETAIL` is imported from `services/authz`, the tools call
    # `_get_request_identity` (typed by `AuthIdentity` from `services/authz`), and the helpers outside the bodies hold the banned names.
    tree = _make_tree(tmp_path, {_MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN})
    assert "dependencies=[Depends(require_admin_dependency)]" in (tree / _ROUTES_KEYS).read_text(encoding="utf-8")
    assert "_get_request_identity()" in (tree / _MCP).read_text(encoding="utf-8")
    assert scan_adapters(tree) == set()
    assert keys_name_violations(_keys_routes_source(), _ROUTES_KEYS, "rotate_key") == set()


@pytest.mark.parametrize("function", _KEYS_FUNCTIONS)
@pytest.mark.parametrize("site", sorted(_KEYS_SITES))
@pytest.mark.parametrize("name", sorted(_KEYS_STORE_NAMES))
def test_scan_flags_a_key_store_name_in_a_keys_handler_or_tool_body(tmp_path: Path, site: str, function: str, name: str) -> None:
    tree, file = _keys_tree_with_use(tmp_path, site, function, f"{name}(request)")
    assert scan_adapters(tree) == {ThinnessViolation(file, f"keys {name}", f"function {function}")}


@pytest.mark.parametrize("function", _KEYS_FUNCTIONS)
@pytest.mark.parametrize("site", sorted(_KEYS_SITES))
@pytest.mark.parametrize("name", sorted(_KEYS_POLICY_NAMES))
def test_scan_flags_a_policy_function_name_in_a_keys_handler_or_tool_body(tmp_path: Path, site: str, function: str, name: str) -> None:
    tree, file = _keys_tree_with_use(tmp_path, site, function, f"{name}(identity)")
    assert scan_adapters(tree) == {ThinnessViolation(file, f"keys {name}", f"function {function}")}


@pytest.mark.parametrize(
    ("statement", "name"),
    [
        ("request.app.state.key_store.get(1)", "key_store"),
        ("self._key_store.list()", "_key_store"),
        ("services.authz.can_manage_key(identity)", "can_manage_key"),
        ("from archon_search.key_manager import KeyStore as Store", "KeyStore"),
        ("from archon_search.services.authz import caller_may_revoke as allowed", "caller_may_revoke"),
    ],
)
def test_scan_flags_a_keys_name_reached_as_an_attribute_or_imported_in_the_body(tmp_path: Path, statement: str, name: str) -> None:
    tree, file = _keys_tree_with_use(tmp_path, "tool", "revoke_key", statement)
    assert scan_adapters(tree) == {ThinnessViolation(file, f"keys {name}", "function revoke_key")}


@pytest.mark.parametrize("site", sorted(_KEYS_SITES))
@pytest.mark.parametrize(
    ("preamble", "statement", "name"),
    [
        ("from archon_search.services.authz import can_manage_key as _c\n", "_c(identity)", "can_manage_key"),
        ("from archon_search.services.authz import caller_may_revoke as allowed\n", "allowed(identity, key)", "caller_may_revoke"),
        ("from archon_search.key_manager import KeyStore as _Store\n", "_Store(path)", "KeyStore"),
        ("from archon_search.services import authz\n_c = authz.can_manage_key\n", "_c(identity)", "can_manage_key"),
        ('_ATTR = "key_store"\n', "getattr(request.app.state, _ATTR)", "key_store"),
        ('_ATTR: str = "require_admin"\n', "globals()[_ATTR]", "require_admin"),
    ],
)
def test_scan_flags_a_module_level_alias_of_a_banned_key_name_used_in_a_body(
    tmp_path: Path, site: str, preamble: str, statement: str, name: str
) -> None:
    tree, file = _keys_tree_with_use(tmp_path, site, "revoke_key", statement, preamble)
    assert scan_adapters(tree) == {ThinnessViolation(file, f"keys {name}", "function revoke_key")}


@pytest.mark.parametrize("site", sorted(_KEYS_SITES))
@pytest.mark.parametrize(
    ("statement", "name"),
    [
        ('getattr(request.app.state, "key_store")', "key_store"),
        ('request.app.state.__dict__["_key_store"]', "_key_store"),
        ('getattr(authz, "can_manage_key")(identity)', "can_manage_key"),
        ('getattr(request.app, "state.key_store")', "key_store"),
    ],
)
def test_scan_flags_a_string_constant_naming_a_banned_key_name_in_a_body(tmp_path: Path, site: str, statement: str, name: str) -> None:
    tree, file = _keys_tree_with_use(tmp_path, site, "create_key", statement)
    assert scan_adapters(tree) == {ThinnessViolation(file, f"keys {name}", "function create_key")}


def test_keys_scan_ignores_a_module_level_alias_the_scanned_function_does_not_use_and_strings_that_only_contain_a_name() -> None:
    source = (
        "from archon_search.services.authz import can_manage_key as _c\n"
        '_ATTR = "key_store"\n\n\n'
        "def _helper():\n    return _c, _ATTR\n\n\n"
        "async def create_key(request):\n"
        '    """Create a key; never call require_admin here."""\n'
        '    return "require_admin_dependency", "key_store_path", "KeyStoreError", "can_manage_keys"\n'
    )
    assert keys_name_violations(source, _ROUTES_KEYS, "create_key") == set()


def test_keys_scan_matches_whole_names_only() -> None:
    source = (
        "async def rotate_key(request):\n"
        "    return require_admin_dependency, KeyStoreError, key_store_path, my_key_store, can_manage_keys, FOREIGN_NAMESPACE_DETAIL\n"
    )
    assert keys_name_violations(source, _ROUTES_KEYS, "rotate_key") == set()


def test_keys_scan_follows_no_helper_and_flags_only_the_given_function() -> None:
    source = (
        "def _check(key_store):\n    return key_store.get(1)\n\n\n"
        "async def create_key(request):\n    return _check(request)\n\n\n"
        "async def other(request):\n    return can_manage_key(request)\n"
    )
    assert keys_name_violations(source, _ROUTES_KEYS, "create_key") == set()
    assert keys_name_violations(source, _ROUTES_KEYS, "other") == {ThinnessViolation(_ROUTES_KEYS, "keys can_manage_key", "function other")}


def test_keys_scan_ignores_a_use_in_the_other_functions_of_the_module(tmp_path: Path) -> None:
    source = _keys_routes_source() + "\n\nasync def unrelated(request):\n    return request.app.state.key_store, require_admin\n"
    assert scan_adapters(_make_tree(tmp_path, {_ROUTES_KEYS: source, _MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN})) == set()


@pytest.mark.parametrize("function", _KEYS_FUNCTIONS)
def test_thinness_scan_refuses_a_keys_route_without_one_of_the_four_handlers(tmp_path: Path, function: str) -> None:
    with pytest.raises(LookupError, match=f"exactly one function named '{function}'"):
        scan_adapters(_make_tree(tmp_path, {_ROUTES_KEYS: _keys_routes_source(omit=function), _MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}))


@pytest.mark.parametrize("function", _KEYS_FUNCTIONS)
def test_thinness_scan_refuses_an_mcp_module_without_one_of_the_four_key_tools(tmp_path: Path, function: str) -> None:
    source = f"{_MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}\n\n{_keys_tools_source(omit=function)}"
    with pytest.raises(LookupError, match=f"exactly one function named '{function}'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


def test_thinness_scan_refuses_a_key_tool_defined_twice(tmp_path: Path) -> None:
    source = f"{_MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}\n\n{_keys_tools_source()}\n{_MCP_KEY_TOOL_SOURCES['create_key']}"
    with pytest.raises(LookupError, match="exactly one function named 'create_key'"):
        scan_adapters(_make_tree(tmp_path, {_MCP: source}))


def test_thinness_scan_raises_filenotfound_for_a_missing_routes_keys(tmp_path: Path) -> None:
    root = _make_tree(tmp_path, {_MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN})
    (root / _ROUTES_KEYS).unlink()
    with pytest.raises(FileNotFoundError, match="routes_keys.py"):
        scan_adapters(root)


_LIST_SITES = ((_ROUTES_COLLECTIONS, _CLEAN_LIST_ROUTE), (_MCP, _CLEAN_LIST_TOOL))
_LIST_NAMES = (
    "count_chunks",
    "count_documents",
    "get_all_collections_meta",
    "get_collection_meta",
    "configured_collection_paths",
    "state_store",
    "recorded_statuses",
    "collection_status",
    "is_visible",
    "DEFAULT_NAMESPACE",
    "default",
)


def _list_tree(tmp_path: Path, file: str, source: str) -> Path:
    if file == _MCP:
        source = f"{_MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN}\n\n{source}"
    return _make_tree(tmp_path, {_MCP: _MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN, file: source})


@pytest.mark.parametrize("form", ["direct", "alias", "helper"])
@pytest.mark.parametrize("name", _LIST_NAMES)
@pytest.mark.parametrize(("file", "clean"), _LIST_SITES, ids=["route", "tool"])
def test_listAdapters_areThin(tmp_path: Path, file: str, clean: str, name: str, form: str) -> None:
    """S1: each membership, count or status use in a fake list body is reported,
    also through a module-level alias or a chain of helpers."""
    literal = name == "default"
    expression = '"default"' if literal else f"store.{name}"
    preamble, statement, reported = "", f"x = {expression}", f"list {name}"
    if form == "alias":
        preamble = f"_alias = {expression}\n" if literal else f"from archon_search.constants import {name} as _alias\n"
        statement = "x = _alias"
    elif form == "helper":
        preamble = f"def _inner():\n    return {expression}\n\n\ndef _outer():\n    return _inner()\n\n\n"
        statement, reported = "_outer()", "list helper _outer"

    found = scan_adapters(_list_tree(tmp_path, file, preamble + _inject(clean, "list_collections", statement)))

    assert found == {ThinnessViolation(file, reported, "function list_collections")}


@pytest.mark.parametrize(("file", "clean"), _LIST_SITES, ids=["route", "tool"])
def test_thinness_scan_refuses_a_tree_without_a_list_body(tmp_path: Path, file: str, clean: str) -> None:
    assert scan_adapters(_list_tree(tmp_path, file, clean)) == set()
    renamed = clean.replace("def list_collections(", "def renamed(")
    root = _list_tree(tmp_path, file, clean)
    path = root / file
    path.write_text(path.read_text(encoding="utf-8").replace(clean, renamed), encoding="utf-8")
    with pytest.raises(LookupError, match="exactly one function named 'list_collections'"):
        scan_adapters(root)


_DETAIL_SITES = (
    (_ROUTES_COLLECTIONS, _CLEAN_DETAIL_ROUTE, "get_collection_info"),
    (_MCP, _CLEAN_DETAIL_TOOL, "get_collection_meta"),
)


@pytest.mark.parametrize("form", ["direct", "alias", "helper"])
@pytest.mark.parametrize("name", [*_LIST_NAMES, "lookup_visible", "get_acl_stats", "is_valid_collection_name"])
@pytest.mark.parametrize(("file", "clean", "function"), _DETAIL_SITES, ids=["route", "tool"])
def test_detailAdapters_areThin(tmp_path: Path, file: str, clean: str, function: str, name: str, form: str) -> None:
    """S1: each visibility, count, ACL or status use in a fake detail body is
    reported, also through a module-level alias or a chain of helpers."""
    literal = name == "default"
    expression = '"default"' if literal else f"store.{name}"
    preamble, statement, reported = "", f"x = {expression}", f"detail {name}"
    if form == "alias":
        preamble = f"_alias = {expression}\n" if literal else f"from archon_search.constants import {name} as _alias\n"
        statement = "x = _alias"
    elif form == "helper":
        preamble = f"def _inner():\n    return {expression}\n\n\ndef _outer():\n    return _inner()\n\n\n"
        statement, reported = "_outer()", "detail helper _outer"

    found = scan_adapters(_list_tree(tmp_path, file, preamble + _inject(clean, function, statement)))

    assert found == {ThinnessViolation(file, reported, f"function {function}")}


@pytest.mark.parametrize(
    ("file", "clean", "function", "statement"),
    [
        (*_DETAIL_SITES[1], 'x = "get_collection_meta"'),
        (*_DETAIL_SITES[1], 'x = _other("get_collection_meta")'),
        (*_DETAIL_SITES[1], 'x = _schema_error(store.get_collection_meta)'),
        (*_DETAIL_SITES[0], 'x = _schema_error("get_collection_meta")'),
    ],
    ids=["bare-string", "other-call", "store-name-in-schema-error", "in-the-route"],
)
def test_detailAdapters_ownNameAllowance_isOnlyTheRenderToolString(
    tmp_path: Path, file: str, clean: str, function: str, statement: str
) -> None:
    """Only the MCP tool's own name, as the string of its render or schema-error call, is allowed (the clean tool holds one)."""
    found = scan_adapters(_list_tree(tmp_path, file, _inject(clean, function, statement)))

    assert found == {ThinnessViolation(file, "detail get_collection_meta", f"function {function}")}


@pytest.mark.parametrize(("file", "clean", "function"), _DETAIL_SITES, ids=["route", "tool"])
def test_thinness_scan_refuses_a_tree_without_a_detail_body(tmp_path: Path, file: str, clean: str, function: str) -> None:
    root = _list_tree(tmp_path, file, clean)
    assert scan_adapters(root) == set()
    path = root / file
    path.write_text(path.read_text(encoding="utf-8").replace(f"def {function}(", "def renamed("), encoding="utf-8")
    with pytest.raises(LookupError, match=f"exactly one function named '{function}'"):
        scan_adapters(root)


_UPDATE_SITES = (
    (_ROUTES_COLLECTIONS, _CLEAN_UPDATE_ROUTE, _UPDATE_ROUTE_HANDLER),
    (_MCP, _CLEAN_UPDATE_TOOL, _UPDATE_MCP_TOOL),
)


@pytest.mark.parametrize("form", ["direct", "helper"])
@pytest.mark.parametrize("name", sorted(_UPDATE_BANNED_NAMES - _DETAIL_BANNED_NAMES))
@pytest.mark.parametrize(("file", "clean", "function"), _UPDATE_SITES, ids=["route", "tool"])
def test_updateAdapter_isThin(tmp_path: Path, file: str, clean: str, function: str, name: str, form: str) -> None:
    preamble, statement, reported = "", f"x = store.{name}", f"update {name}"
    if form == "helper":
        preamble = f"def _inner():\n    return store.{name}\n\n\n"
        statement, reported = "_inner()", "update helper _inner"
    found = scan_adapters(_list_tree(tmp_path, file, preamble + _inject(clean, function, statement)))

    assert found == {ThinnessViolation(file, reported, f"function {function}")}


_DOCUMENT_SITES = (
    (_ROUTES_COLLECTIONS, _CLEAN_DOCUMENTS_ROUTE, _DOCUMENTS_ROUTE_HANDLER),
    (_MCP, _CLEAN_DOCUMENTS_TOOL, _DOCUMENTS_MCP_TOOL),
)


_DOCUMENT_NAMES = (
    *_LIST_NAMES,
    "lookup_visible",
    "get_acl_stats",
    "is_valid_collection_name",
    "list_documents",
    "list_chunk_ids",
    "search_store",
    "store",
    "_validate_collection",
    "_validate_namespace",
    "is_acl_allowed",
    "default_collection",
)


@pytest.mark.parametrize("form", ["direct", "alias", "helper"])
@pytest.mark.parametrize("name", _DOCUMENT_NAMES)
@pytest.mark.parametrize(("file", "clean", "function"), _DOCUMENT_SITES, ids=["route", "tool"])
def test_documentAdapters_areThin(tmp_path: Path, file: str, clean: str, function: str, name: str, form: str) -> None:
    """S2: each store or metadata read, visibility, name validation or default in a fake document list body is
    reported, also through a module-level alias or a chain of helpers."""
    literal = name == "default"
    expression = '"default"' if literal else f"reader.{name}"
    preamble, statement, reported = "", f"x = {expression}", f"documents {name}"
    if form == "alias":
        preamble = f"_alias = {expression}\n" if literal else f"from archon_search.constants import {name} as _alias\n"
        statement = "x = _alias"
    elif form == "helper":
        preamble = f"def _inner():\n    return {expression}\n\n\ndef _outer():\n    return _inner()\n\n\n"
        statement, reported = "_outer()", "documents helper _outer"

    found = scan_adapters(_list_tree(tmp_path, file, preamble + _inject(clean, function, statement)))

    assert found == {ThinnessViolation(file, reported, f"function {function}")}


_DELETE_NAMES = (*_DOCUMENT_NAMES, "delete_document", "pipeline", "collection_owners", "is_valid_doc_id")


_DELETE_SITES = (
    (_ROUTES_COLLECTIONS, _CLEAN_DELETE_ROUTE, _DELETE_ROUTE_HANDLER),
    (_MCP, _CLEAN_DELETE_TOOL, _DELETE_MCP_TOOL),
)


@pytest.mark.parametrize("name", _DELETE_NAMES)
@pytest.mark.parametrize(("file", "clean", "function"), _DELETE_SITES, ids=["route", "tool"])
def test_documentDeleteAdapters_areThin(tmp_path: Path, file: str, clean: str, function: str, name: str) -> None:
    """Each banned name in a fake document delete body is reported."""
    expression = '"default"' if name == "default" else f"reader.{name}"
    source = _inject(clean, function, f"x = {expression}")

    found = scan_adapters(_list_tree(tmp_path, file, source))

    # ``in``: a banned name that is also a fixture tool's name adds a ``helper`` violation beside the direct one.
    assert ThinnessViolation(file, f"documents {name}", f"function {function}") in found


_EXPIRING_SITES = (
    (_ROUTES_COLLECTIONS, _CLEAN_EXPIRING_ROUTE, _EXPIRING_ROUTE_HANDLER),
    (_MCP, _CLEAN_EXPIRING_TOOL, _EXPIRING_MCP_TOOL),
)


@pytest.mark.parametrize("form", ["direct", "alias", "helper"])
@pytest.mark.parametrize(
    "name",
    [
        *_DOCUMENT_NAMES,
        "list_expiring_documents",
        "query_expiring_chunks",
        "datetime",
        "timedelta",
        "normalize_iso_utc",
        "EXPIRING_DEFAULT_WITHIN_HOURS",
    ],
)
@pytest.mark.parametrize(("file", "clean", "function"), _EXPIRING_SITES, ids=["route", "tool"])
def test_expiringAdapters_areThin(tmp_path: Path, file: str, clean: str, function: str, name: str, form: str) -> None:
    """S12: each store read, visibility, default or clock use in a fake expiring list body is reported,
    also through a module-level alias or a chain of helpers."""
    literal = name == "default"
    expression = '"default"' if literal else f"reader.{name}"
    preamble, statement, reported = "", f"x = {expression}", f"documents {name}"
    if form == "alias":
        preamble = f"_alias = {expression}\n" if literal else f"from archon_search.constants import {name} as _alias\n"
        statement = "x = _alias"
    elif form == "helper":
        preamble = f"def _inner():\n    return {expression}\n\n\ndef _outer():\n    return _inner()\n\n\n"
        statement, reported = "_outer()", "documents helper _outer"

    found = scan_adapters(_list_tree(tmp_path, file, preamble + _inject(clean, function, statement)))

    assert found == {ThinnessViolation(file, reported, f"function {function}")}


@pytest.mark.parametrize("name", ["drop_collection", "delete_collection_meta", "save_config", "lock_for", "store", "require_admin", "admin", "pinned_collections", "collections"])
@pytest.mark.parametrize(
    ("file", "clean", "function"),
    [
        (_ROUTES_COLLECTIONS, _CLEAN_REMOVE_ROUTE, _REMOVE_ROUTE_HANDLER),
        (_MCP, _CLEAN_REMOVE_TOOL, _REMOVE_MCP_TOOL),
    ],
    ids=["route", "tool"],
)
def test_collectionDeleteAdapters_areThin(tmp_path: Path, file: str, clean: str, function: str, name: str) -> None:
    """Each banned name in a fake collection delete body is reported."""
    source = _inject(clean, function, f"x = reader.{name}")

    found = scan_adapters(_list_tree(tmp_path, file, source))

    assert ThinnessViolation(file, f"remove {name}", f"function {function}") in found


@pytest.mark.parametrize("name", ["reserve_ingest_slot", "validate_ingest_source", "update_collection_meta", "job_store", "save_config", "admin"])
@pytest.mark.parametrize(
    ("file", "clean", "function"),
    [
        (_ROUTES_COLLECTIONS, _CLEAN_ADD_ROUTE, _ADD_ROUTE_HANDLER),
        (_MCP, _CLEAN_ADD_TOOL, _ADD_MCP_TOOL),
    ],
    ids=["route", "tool"],
)
def test_collectionAddAdapters_areThin(tmp_path: Path, file: str, clean: str, function: str, name: str) -> None:
    """Each banned name in a fake collection add body is reported."""
    source = _inject(clean, function, f"x = reader.{name}")

    found = scan_adapters(_list_tree(tmp_path, file, source))

    assert ThinnessViolation(file, f"add {name}", f"function {function}") in found


@pytest.mark.parametrize("name", ["lookup_visible", "create_collection_job", "job_store", "start_task", "JobStatus"])
@pytest.mark.parametrize(
    ("file", "clean"),
    [(_ROUTES_COLLECTIONS, _CLEAN_REFRESH_ROUTE), (_MCP, _CLEAN_REFRESH_TOOL)],
    ids=["route", "tool"],
)
def test_metadataReindexAdapters_areThin(tmp_path: Path, file: str, clean: str, name: str) -> None:
    """Each banned name in a fake metadata reindex body is reported."""
    source = _inject(clean, _REFRESH_ADAPTER, f"x = reader.{name}")

    found = scan_adapters(_list_tree(tmp_path, file, source))

    assert ThinnessViolation(file, f"refresh {name}", f"function {_REFRESH_ADAPTER}") in found


@pytest.mark.parametrize("name", ["lookup_visible", "create_reindex", "reindex_job_id", "start_task", "get_or_load"])
@pytest.mark.parametrize(
    ("file", "clean"),
    [(_ROUTES_COLLECTIONS, _CLEAN_REINDEX_ROUTE), (_MCP, _CLEAN_REINDEX_TOOL)],
    ids=["route", "tool"],
)
def test_reindexAdapters_areThin(tmp_path: Path, file: str, clean: str, name: str) -> None:
    """Each banned name in a fake reindex body is reported."""
    source = _inject(clean, _REINDEX_ADAPTER, f"x = reader.{name}")

    found = scan_adapters(_list_tree(tmp_path, file, source))

    assert ThinnessViolation(file, f"reindex {name}", f"function {_REINDEX_ADAPTER}") in found


@pytest.mark.parametrize(
    "name",
    [
        "validate_ingest_source",
        "validate_glob_pattern",
        "collection_problem",
        "reserve_ingest_slot",
        "collection_writer",
        "job_store",
        "pipeline",
        "embedder_cache",
        "max_file_mb",
        "is_dir",
        "StoreBusyError",
        "PathUnsafeError",
    ],
)
@pytest.mark.parametrize(
    ("file", "clean", "function"),
    [
        (_ROUTES_JOBS, _CLEAN_INGEST_ROUTE, _INGEST_ROUTE_HANDLER),
        *((_MCP, _CLEAN_INGEST_TOOLS, tool) for tool in _INGEST_MCP_TOOLS),
    ],
    ids=["route", *_INGEST_MCP_TOOLS],
)
def test_ingestAdapters_holdNoIngestRule(tmp_path: Path, file: str, clean: str, function: str, name: str) -> None:
    """The real adapters pass; the same rule written into a fake route or tool body is reported."""
    assert scan_adapters(_list_tree(tmp_path, file, clean)) == set()
    source = _inject(clean, function, f"x = reader.{name}")

    found = scan_adapters(_list_tree(tmp_path, file, source))

    assert ThinnessViolation(file, f"ingest {name}", f"function {function}") in found


_INGEST_SITES = (
    (_ROUTES_JOBS, _CLEAN_INGEST_ROUTE, _INGEST_ROUTE_HANDLER),
    *((_MCP, _CLEAN_INGEST_TOOLS, tool) for tool in _INGEST_MCP_TOOLS),
)
_INGEST_SITE_IDS = ("route", *_INGEST_MCP_TOOLS)


@pytest.mark.parametrize("form", ["direct", "alias", "helper"])
@pytest.mark.parametrize("name", [*_INGEST_MCP_TOOLS, "validate_ingest_path"])
@pytest.mark.parametrize(("file", "clean", "function"), _INGEST_SITES, ids=_INGEST_SITE_IDS)
def test_ingestAdapters_flagPipelineMethodsAliasesAndHelpers(
    tmp_path: Path, file: str, clean: str, function: str, name: str, form: str
) -> None:
    """A pipeline method named like a tool, or a rule, is reported: directly, through an alias or a chain of helpers."""
    preamble, statement, reported = "", f"x = reader.{name}", f"ingest {name}"
    if form == "alias":
        preamble, statement = f"from archon_search.anywhere import {name} as _alias\n", "x = _alias"
    elif form == "helper":
        preamble = f"def _inner():\n    return reader.{name}\n\n\ndef _outer():\n    return _inner()\n\n\n"
        statement, reported = "_outer()", "ingest helper _outer"

    found = scan_adapters(_list_tree(tmp_path, file, preamble + _inject(clean, function, statement)))

    assert found == {ThinnessViolation(file, reported, f"function {function}")}


@pytest.mark.parametrize(
    ("site", "statement", "name"),
    [
        (1, 'x = "ingest_file"', "ingest_file"),
        (1, 'x = _other("ingest_file")', "ingest_file"),
        (1, "x = _ingest(reader.ingest_file)", "ingest_file"),
        (1, 'x = _ingest("ingest_directory")', "ingest_directory"),
        (0, 'x = _ingest("ingest_file")', "ingest_file"),
    ],
    ids=["bare-string", "other-call", "method-in-own-call", "other-tools-name", "in-the-route"],
)
def test_ingestAdapters_ownNameAllowance_isOnlyTheToolsOwnString(
    tmp_path: Path, site: int, statement: str, name: str
) -> None:
    """Only a tool's own name, as the string argument of ``_ingest``, is allowed (each clean tool holds one)."""
    file, clean, function = _INGEST_SITES[site]

    found = scan_adapters(_list_tree(tmp_path, file, _inject(clean, function, statement)))

    assert found == {ThinnessViolation(file, f"ingest {name}", f"function {function}")}


@pytest.mark.parametrize("tool", _INGEST_MCP_TOOLS)
def test_thinness_scan_flags_a_forbidden_import_in_an_ingest_tool_body(tmp_path: Path, tool: str) -> None:
    preamble = "from archon_search.services.validators import validate_top_k\n"
    source = preamble + _inject(_CLEAN_INGEST_TOOLS, tool, "validate_top_k(1)")

    found = scan_adapters(_list_tree(tmp_path, _MCP, source))

    assert found == {ThinnessViolation(_MCP, f"{_PKG}.services.validators", f"function {tool}")}
