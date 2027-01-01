"""The field-level parity mapping (plan C9 and C10, brief Q3): every search, search-with-context, explain, route, jobs, document-list, document-delete, expiring-list, collection-update, collection-delete, collection-add and ingest command field and result field, and where each lives.

Plain data like ``registry.py``: lists, dicts and string constants, no imports and no behaviour, so a test can deep-copy and
mutate it. The shape, the field naming and the failure kinds are documented in ``tests/parity/field_parity.py``; the checker
reads the live schemas and compares them with this mapping. The shim is waived wholesale as adapter policy (it has its own
protocol envelope and ignores a request ``top_k``), so no row maps it.

The command carries two include-metadata flags: the top-level ``include_metadata`` reaches REST, MCP and the CLI, and
``filters.include_metadata`` reaches REST only (MCP and the CLI carry one flag each, which fills the top-level one).
A surface field that maps to no command field is a failure, bar the CLI transport options of ``TRANSPORT_EXEMPTIONS`` (the ``JOBS_*`` tables pass their own per-operation exemption lists).
The ``SWC_*`` tables further down are the same mapping for search with context (plan C10), over its own surface set, and the
``EXPLAIN_*`` tables the same mapping for explain (plan C10 of the explain slice), the ``ROUTE_*`` tables for route (plan C10 of the route slice), the ``JOBS_*`` tables for jobs (plan C9 of the jobs slice: list and get are two operations, so two tables each; plan C9 of the job resume and cancel slice adds ``JOBS_RESUME_*`` and ``JOBS_CANCEL_*``), the ``KEYS_*`` tables for keys (plan C9 of the keys slice: create, list, revoke and rotate are four operations, so four tables each).
"""

_ONE_INCLUDE_METADATA_FLAG = (
    "MCP and the CLI carry one include-metadata flag, which fills the command's top-level include_metadata; "
    "the service ORs it with filters.include_metadata (C1, C8)"
)
_SHOWN_AS_ACL_GATE = (
    "Raw stored ACL provenance: the responses show it only through results[].acl_gate (sanitised, present when "
    "acl_context was requested)"
)
_REQUEST_FLAG_NOT_ECHOED = (
    "The ORed request flag decides whether the adapter blanks results[].metadata; no response field echoes it"
)

# The CLI options that carry no command field: they shape the transport, not the search.
TRANSPORT_EXEMPTIONS = {"cli_options": ["--json", "--api-url", "--api-key"]}

# One row per command field (``SearchCommand``, ``filters`` nested): REST property, MCP parameter, CLI option or argument.
# ``--collection`` fills ``collection`` (one value) or ``collections`` (several).
REQUEST_FIELD_MAPPINGS = [
    {"command_field": "query", "rest_field": "query", "mcp_param": "query", "cli_option": "query"},
    {"command_field": "collection", "rest_field": "collection", "mcp_param": "collection", "cli_option": "--collection"},
    {
        "command_field": "collections",
        "rest_field": "collections",
        "mcp_param": "collections",
        "cli_option": "--collection",
    },
    {"command_field": "top_k", "rest_field": "top_k", "mcp_param": "top_k", "cli_option": "--top-k"},
    {
        "command_field": "filters.file_type",
        "rest_field": "filters.file_type",
        "mcp_param": "file_type",
        "cli_option": "--file-type",
    },
    {
        "command_field": "filters.source_path_prefix",
        "rest_field": "filters.source_path_prefix",
        "mcp_param": "source_path_prefix",
        "cli_option": "--source-path-prefix",
    },
    {
        "command_field": "filters.source_path_glob",
        "rest_field": "filters.source_path_glob",
        "mcp_param": "source_path_glob",
        "cli_option": "--source-path-glob",
    },
    {
        "command_field": "filters.indexed_after",
        "rest_field": "filters.indexed_after",
        "mcp_param": "indexed_after",
        "cli_option": "--indexed-after",
    },
    {
        "command_field": "filters.indexed_before",
        "rest_field": "filters.indexed_before",
        "mcp_param": "indexed_before",
        "cli_option": "--indexed-before",
    },
    {
        "command_field": "filters.language",
        "rest_field": "filters.language",
        "mcp_param": "language",
        "cli_option": "--language",
    },
    {
        "command_field": "filters.include_metadata",
        "rest_field": "filters.include_metadata",
        "waived_surfaces": ["mcp", "cli"],
        "waiver_reason": _ONE_INCLUDE_METADATA_FLAG,
    },
    {
        "command_field": "include_metadata",
        "rest_field": "include_metadata",
        "mcp_param": "include_metadata",
        "cli_option": "--include-metadata",
    },
    {
        "command_field": "hyde",
        "rest_field": "hyde",
        "mcp_param": "hyde",
        "cli_option": "--hyde",
    },
    {
        "command_field": "rag_fusion",
        "rest_field": "rag_fusion",
        "mcp_param": "rag_fusion",
        "cli_option": "--rag-fusion",
    },
    {
        "command_field": "graph_mode",
        "rest_field": "graph_mode",
        "mcp_param": "graph_mode",
        "cli_option": "--graph-mode",
    },
    {
        "command_field": "scope_filter",
        "rest_field": "scope_filter",
        "mcp_param": "scope_filter",
        "cli_option": "--scope-filter",
    },
    {
        "command_field": "acl_context",
        "rest_field": "acl_context",
        "mcp_param": "acl_context",
        "cli_option": "--acl-context",
    },
]

# One row per result field (``SearchOutcome``, hits and nested models as dotted paths, ``[]`` for a list): REST's
# ``SearchResponse`` field and the MCP ``search`` response field. The CLI's ``--json`` prints the REST body.
RESPONSE_FIELD_MAPPINGS = [
    {"result_field": "results[].result.doc_id", "rest_field": "results[].doc_id", "mcp_field": "results[].doc_id"},
    {"result_field": "results[].result.chunk_id", "rest_field": "results[].chunk_id", "mcp_field": "results[].chunk_id"},
    {"result_field": "results[].result.text", "rest_field": "results[].text", "mcp_field": "results[].text"},
    {"result_field": "results[].result.score", "rest_field": "results[].score", "mcp_field": "results[].score"},
    {"result_field": "results[].result.source_path", "rest_field": "results[].source_path", "mcp_field": "results[].source_path"},
    {"result_field": "results[].result.file_type", "rest_field": "results[].file_type", "mcp_field": "results[].file_type"},
    {"result_field": "results[].result.language", "rest_field": "results[].language", "mcp_field": "results[].language"},
    {"result_field": "results[].result.indexed_at", "rest_field": "results[].indexed_at", "mcp_field": "results[].indexed_at"},
    {"result_field": "results[].result.updated_at", "rest_field": "results[].updated_at", "mcp_field": "results[].updated_at"},
    {"result_field": "results[].result.ingested_by", "rest_field": "results[].ingested_by", "mcp_field": "results[].ingested_by"},
    {"result_field": "results[].result.metadata", "rest_field": "results[].metadata", "mcp_field": "results[].metadata"},
    {"result_field": "results[].result.acl", "rest_field": "results[].acl", "mcp_field": "results[].acl"},
    {"result_field": "results[].result.collection", "rest_field": "results[].collection", "mcp_field": "results[].collection"},
    {"result_field": "results[].result.reranker_score", "rest_field": "results[].reranker_score", "mcp_field": "results[].reranker_score"},
    {"result_field": "results[].result.acl_source", "waived_surfaces": ["rest", "mcp"], "waiver_reason": _SHOWN_AS_ACL_GATE},
    {"result_field": "results[].result.acl_sidecar_path", "waived_surfaces": ["rest", "mcp"], "waiver_reason": _SHOWN_AS_ACL_GATE},
    {"result_field": "results[].result.acl_warning", "waived_surfaces": ["rest", "mcp"], "waiver_reason": _SHOWN_AS_ACL_GATE},
    {"result_field": "results[].acl_gate.allowed_principals", "rest_field": "results[].acl_gate.allowed_principals", "mcp_field": "results[].acl_gate.allowed_principals"},
    {"result_field": "results[].acl_gate.source", "rest_field": "results[].acl_gate.source", "mcp_field": "results[].acl_gate.source"},
    {"result_field": "results[].acl_gate.sidecar_path", "rest_field": "results[].acl_gate.sidecar_path", "mcp_field": "results[].acl_gate.sidecar_path"},
    {"result_field": "results[].acl_gate.warnings", "rest_field": "results[].acl_gate.warnings", "mcp_field": "results[].acl_gate.warnings"},
    {"result_field": "acl_filtered", "rest_field": "acl_filtered", "mcp_field": "acl_filtered"},
    {"result_field": "excluded_collections[].name", "rest_field": "excluded_collections[].name", "mcp_field": "excluded_collections[].name"},
    {"result_field": "excluded_collections[].reason", "rest_field": "excluded_collections[].reason", "mcp_field": "excluded_collections[].reason"},
    {"result_field": "embedding_model", "rest_field": "embedding_model", "mcp_field": "embedding_model"},
    {"result_field": "hyde_applied", "rest_field": "hyde_applied", "mcp_field": "hyde_applied"},
    {"result_field": "rag_fusion_applied", "rest_field": "rag_fusion_applied", "mcp_field": "rag_fusion_applied"},
    {"result_field": "rag_fusion_queries_used", "rest_field": "rag_fusion_queries_used", "mcp_field": "rag_fusion_queries_used"},
    {"result_field": "rag_fusion_attempted", "rest_field": "rag_fusion_attempted", "mcp_field": "rag_fusion_attempted"},
    {"result_field": "graph_expansion_applied", "rest_field": "graph_expansion_applied", "mcp_field": "graph_expansion_applied"},
    {"result_field": "expansion_used", "rest_field": "expansion_used", "mcp_field": "expansion_used"},
    {"result_field": "expansion_warning", "rest_field": "expansion_warning", "mcp_field": "expansion_warning"},
    {"result_field": "applied_filters.file_type", "rest_field": "applied_filters.file_type", "mcp_field": "applied_filters.file_type"},
    {"result_field": "applied_filters.source_path_prefix", "rest_field": "applied_filters.source_path_prefix", "mcp_field": "applied_filters.source_path_prefix"},
    {"result_field": "applied_filters.source_path_glob", "rest_field": "applied_filters.source_path_glob", "mcp_field": "applied_filters.source_path_glob"},
    {"result_field": "applied_filters.indexed_after", "rest_field": "applied_filters.indexed_after", "mcp_field": "applied_filters.indexed_after"},
    {"result_field": "applied_filters.indexed_before", "rest_field": "applied_filters.indexed_before", "mcp_field": "applied_filters.indexed_before"},
    {"result_field": "applied_filters.language", "rest_field": "applied_filters.language", "mcp_field": "applied_filters.language"},
    {"result_field": "applied_filters.include_metadata", "rest_field": "applied_filters.include_metadata", "mcp_field": "applied_filters.include_metadata"},
    {"result_field": "ppr_entities_matched", "rest_field": "ppr_entities_matched", "mcp_field": "ppr_entities_matched"},
    {
        "result_field": "include_metadata",
        "waived_surfaces": ["rest", "mcp"],
        "waiver_reason": _REQUEST_FLAG_NOT_ECHOED,
    },
]


# ---------------------------------------------------------------------------
# Search with context (plan C10): its own tables, same shape. No ``graph_mode`` and no ``collections`` row: neither exists
# on any surface of this command, so no waiver is needed. ``collection`` is required and single; the CLI option is required.
# ---------------------------------------------------------------------------

_NEIGHBOUR_SERVICE_ONLY = (
    "Service-internal value of a neighbour chunk: never leaves the server; REST and MCP carry the neighbour's "
    "document, text and metadata fields and its acl list, and nothing else (C1, C5, C6)"
)
_SHOWN_AS_RESULT_ACL_GATE = (
    "Raw stored ACL provenance: the responses show it only through results[].result.acl_gate (sanitised, present "
    "when acl_context was requested)"
)
_NEIGHBOUR_ACL_PROVENANCE = (
    "Raw stored ACL provenance of a neighbour: neighbours carry their acl list and no gate; the responses show "
    "provenance only through a hit's results[].result.acl_gate (sanitised, present when acl_context was requested)"
)

_SWC_REQUEST_FIELDS = (
    ("query", "query", "query", "query"),
    ("collection", "collection", "collection", "--collection"),
    ("top_k", "top_k", "top_k", "--top-k"),
    ("context_window", "context_window", "context_window", "--context-window"),
    ("filters.file_type", "filters.file_type", "file_type", "--file-type"),
    ("filters.source_path_prefix", "filters.source_path_prefix", "source_path_prefix", "--source-path-prefix"),
    ("filters.source_path_glob", "filters.source_path_glob", "source_path_glob", "--source-path-glob"),
    ("filters.indexed_after", "filters.indexed_after", "indexed_after", "--indexed-after"),
    ("filters.indexed_before", "filters.indexed_before", "indexed_before", "--indexed-before"),
    ("filters.language", "filters.language", "language", "--language"),
    ("include_metadata", "include_metadata", "include_metadata", "--include-metadata"),
    ("hyde", "hyde", "hyde", "--hyde"),
    ("rag_fusion", "rag_fusion", "rag_fusion", "--rag-fusion"),
    ("scope_filter", "scope_filter", "scope_filter", "--scope-filter"),
    ("acl_context", "acl_context", "acl_context", "--acl-context"),
)

SWC_REQUEST_FIELD_MAPPINGS = [
    {"command_field": command, "rest_field": rest, "mcp_param": mcp, "cli_option": cli}
    for command, rest, mcp, cli in _SWC_REQUEST_FIELDS
] + [
    {
        "command_field": "filters.include_metadata",
        "rest_field": "filters.include_metadata",
        "waived_surfaces": ["mcp", "cli"],
        "waiver_reason": _ONE_INCLUDE_METADATA_FLAG,
    },
]

# Hit leaves: the service's ``results[].result.*`` is REST's and MCP's ``results[].result.*``; the gate sits under ``result`` on
# the wire (``results[].result.acl_gate.*``) and beside it in the service.
_SWC_HIT_LEAVES = (
    "doc_id",
    "chunk_id",
    "text",
    "score",
    "source_path",
    "file_type",
    "language",
    "indexed_at",
    "updated_at",
    "ingested_by",
    "metadata",
    "acl",
    "collection",
    "reranker_score",
)
_SWC_ACL_GATE_LEAVES = ("allowed_principals", "source", "sidecar_path", "warnings")
_SWC_DERIVED_FIELDS = (
    "acl_filtered",
    "embedding_model",
    "hyde_applied",
    "rag_fusion_applied",
    "rag_fusion_queries_used",
    "rag_fusion_attempted",
    "expansion_used",
    "expansion_warning",
    "applied_filters.file_type",
    "applied_filters.source_path_prefix",
    "applied_filters.source_path_glob",
    "applied_filters.indexed_after",
    "applied_filters.indexed_before",
    "applied_filters.language",
    "applied_filters.include_metadata",
)
# Neighbour leaves the wire carries, and the service-only ones waived on REST and MCP with their reason.
_SWC_NEIGHBOUR_LEAVES = (
    "doc_id",
    "chunk_id",
    "text",
    "source_path",
    "indexed_at",
    "file_type",
    "language",
    "metadata",
    "ingested_by",
    "updated_at",
    "acl",
)
_SWC_NEIGHBOUR_WAIVED = (
    ("vector", _NEIGHBOUR_SERVICE_ONLY),
    ("scopes", _NEIGHBOUR_SERVICE_ONLY),
    ("expires_at", _NEIGHBOUR_SERVICE_ONLY),
    ("start_offset", _NEIGHBOUR_SERVICE_ONLY),
    ("end_offset", _NEIGHBOUR_SERVICE_ONLY),
    ("custom_score", _NEIGHBOUR_SERVICE_ONLY),
    ("acl_source", _NEIGHBOUR_ACL_PROVENANCE),
    ("acl_sidecar_path", _NEIGHBOUR_ACL_PROVENANCE),
    ("acl_warning", _NEIGHBOUR_ACL_PROVENANCE),
)
_NEIGHBOUR_SIDES = ("context_before", "context_after")

SWC_RESPONSE_FIELD_MAPPINGS = (
    [
        {
            "result_field": f"results[].result.{leaf}",
            "rest_field": f"results[].result.{leaf}",
            "mcp_field": f"results[].result.{leaf}",
        }
        for leaf in _SWC_HIT_LEAVES
    ]
    + [
        {"result_field": f"results[].result.{leaf}", "waived_surfaces": ["rest", "mcp"], "waiver_reason": _SHOWN_AS_RESULT_ACL_GATE}
        for leaf in ("acl_source", "acl_sidecar_path", "acl_warning")
    ]
    + [
        {
            "result_field": f"results[].acl_gate.{leaf}",
            "rest_field": f"results[].result.acl_gate.{leaf}",
            "mcp_field": f"results[].result.acl_gate.{leaf}",
        }
        for leaf in _SWC_ACL_GATE_LEAVES
    ]
    + [
        {
            "result_field": f"results[].{side}[].{leaf}",
            "rest_field": f"results[].{side}[].{leaf}",
            "mcp_field": f"results[].{side}[].{leaf}",
        }
        for side in _NEIGHBOUR_SIDES
        for leaf in _SWC_NEIGHBOUR_LEAVES
    ]
    + [
        {
            "result_field": f"results[].{side}[].{leaf}",
            "waived_surfaces": ["rest", "mcp"],
            "waiver_reason": reason,
        }
        for side in _NEIGHBOUR_SIDES
        for leaf, reason in _SWC_NEIGHBOUR_WAIVED
    ]
    + [{"result_field": field, "rest_field": field, "mcp_field": field} for field in _SWC_DERIVED_FIELDS]
    + [{"result_field": "include_metadata", "waived_surfaces": ["rest", "mcp"], "waiver_reason": _REQUEST_FLAG_NOT_ECHOED}]
)


# ---------------------------------------------------------------------------
# Explain (plan C10 of the explain slice): its own tables, same shape. Nine request fields, no ``filters``, ``include_metadata``
# or ``acl_context`` on any surface, so no request waiver. The MCP tool returns REST's ``ExplainResponse``, so the REST and MCP
# response names are identical.
# ---------------------------------------------------------------------------

_EXPLAIN_RAW_ACL_PROVENANCE = (
    "Raw stored ACL provenance: the responses show it only through results[].acl_gate (always built for a result)"
)
_EXPLAIN_NEAR_MISS_ACL_PROVENANCE = (
    "Raw stored ACL provenance of a near-miss: near-misses carry their acl list and no gate; the responses show provenance "
    "only through a result's results[].acl_gate"
)
_EXPLAIN_SCOPES_SERVICE_ONLY = (
    "Scope tags of the stored row: a service-internal value that no explain response carries (results or near-misses)"
)
_EXPLAIN_NEAR_MISS_TEXT = "A near-miss is a cut candidate: the response carries its breakdown and metadata, never its text (S4)"
_EXPLAIN_NEAR_MISS_GRAPH_PROVENANCE = (
    "Graph traversal chain of a near-miss: the response shows it on results only, near-misses carry no graph_provenance"
)

# ``--collection`` fills ``collection`` (one value) or ``collections`` (several); ``--no-rerank`` is the inverse of ``rerank``:
# the comparison is by option name only, so no waiver is needed (plan Q15).
_EXPLAIN_REQUEST_FIELDS = (
    ("query", "query", "query", "query"),
    ("collection", "collection", "collection", "--collection"),
    ("collections", "collections", "collections", "--collection"),
    ("top_k", "top_k", "top_k", "--top-k"),
    ("rerank", "rerank", "rerank", "--no-rerank"),
    ("hyde", "hyde", "hyde", "--hyde"),
    ("rag_fusion", "rag_fusion", "rag_fusion", "--rag-fusion"),
    ("graph_mode", "graph_mode", "graph_mode", "--graph-mode"),
    ("scope_filter", "scope_filter", "scope_filter", "--scope-filter"),
)

EXPLAIN_REQUEST_FIELD_MAPPINGS = [
    {"command_field": command, "rest_field": rest, "mcp_param": mcp, "cli_option": cli}
    for command, rest, mcp, cli in _EXPLAIN_REQUEST_FIELDS
]

# The service's ``results[].candidate.*`` is the wire's flat ``results[].*``, its ``score_breakdown.*`` the wire's ``breakdown.*``;
# the gate sits beside the candidate in the service and on the result on the wire. A near-miss is the candidate itself.
_EXPLAIN_CANDIDATE_LEAVES = (
    "doc_id",
    "chunk_id",
    "source_path",
    "file_type",
    "indexed_at",
    "updated_at",
    "ingested_by",
    "language",
    "metadata",
    "acl",
    "collection",
)
_EXPLAIN_RESULT_ONLY_LEAVES = ("text",)
_EXPLAIN_ACL_PROVENANCE_LEAVES = ("acl_source", "acl_sidecar_path", "acl_warning")
_EXPLAIN_BREAKDOWN_LEAVES = (
    "vector_rank",
    "vector_score",
    "vector_score_kind",
    "fts_rank",
    "fts_score",
    "fts_score_kind",
    "reranker_score",
    "rrf_score",
)
_EXPLAIN_GRAPH_STEP_LEAVES = ("entity", "entity_id", "relationship", "community_id", "chunk_id")
_EXPLAIN_ACL_GATE_LEAVES = ("allowed_principals", "source", "sidecar_path", "warnings")
_EXPLAIN_ROUTING_LEAVES = (
    "invoked",
    "chosen_collection",
    "confidence_threshold",
    "chosen_below_threshold",
    "candidates[].collection",
    "candidates[].centroid_score",
)
_EXPLAIN_DERIVED_FIELDS = (
    "rerank",
    "collection",
    "acl_filtered",
    "embedding_model",
    "hyde_applied",
    "stage_timings_ms",
    "rag_fusion_applied",
    "rag_fusion_queries_used",
    "rag_fusion_attempted",
    "rag_fusion_failure_reason",
    "rag_fusion_sub_queries[].variant_index",
    "rag_fusion_sub_queries[].result_count",
    "rag_fusion_sub_queries[].top_doc_ids",
    "graph_mode_applied",
    "ppr_entities_matched",
    "excluded_collections[].name",
    "excluded_collections[].reason",
)


# The wire ``score`` is the reranker score when a reranker ran, else the RRF score (``_final_score`` in ``server/schemas.py``);
# the service outcome has no such leaf, so both score leaves of the breakdown feed it as well as their own breakdown field.
_EXPLAIN_SCORE_FEEDS = ("reranker_score", "rrf_score")

# Service-only leaves, waived on REST and MCP with their reason (the thinner wire never carries them).
_EXPLAIN_SERVICE_ONLY = (
    [(f"results[].candidate.{leaf}", _EXPLAIN_RAW_ACL_PROVENANCE) for leaf in _EXPLAIN_ACL_PROVENANCE_LEAVES]
    + [("results[].candidate.scopes", _EXPLAIN_SCOPES_SERVICE_ONLY)]
    + [(f"near_misses[].{leaf}", _EXPLAIN_NEAR_MISS_ACL_PROVENANCE) for leaf in _EXPLAIN_ACL_PROVENANCE_LEAVES]
    + [("near_misses[].scopes", _EXPLAIN_SCOPES_SERVICE_ONLY), ("near_misses[].text", _EXPLAIN_NEAR_MISS_TEXT)]
    + [(f"near_misses[].graph_provenance.steps[].{leaf}", _EXPLAIN_NEAR_MISS_GRAPH_PROVENANCE) for leaf in _EXPLAIN_GRAPH_STEP_LEAVES]
)

EXPLAIN_RESPONSE_FIELD_MAPPINGS = (
    [
        {"result_field": f"results[].candidate.{leaf}", "rest_field": f"results[].{leaf}", "mcp_field": f"results[].{leaf}"}
        for leaf in _EXPLAIN_CANDIDATE_LEAVES + _EXPLAIN_RESULT_ONLY_LEAVES
    ]
    + [
        {"result_field": f"{source}.score_breakdown.{leaf}", "rest_field": names, "mcp_field": names}
        for source, wire in (("results[].candidate", "results[]"), ("near_misses[]", "near_misses[]"))
        for leaf in _EXPLAIN_BREAKDOWN_LEAVES
        for names in ([f"{wire}.breakdown.{leaf}", f"{wire}.score"] if leaf in _EXPLAIN_SCORE_FEEDS else f"{wire}.breakdown.{leaf}",)
    ]
    + [
        {
            "result_field": f"results[].candidate.graph_provenance.steps[].{leaf}",
            "rest_field": f"results[].graph_provenance.steps[].{leaf}",
            "mcp_field": f"results[].graph_provenance.steps[].{leaf}",
        }
        for leaf in _EXPLAIN_GRAPH_STEP_LEAVES
    ]
    + [
        {
            "result_field": f"results[].acl_gate.{leaf}",
            "rest_field": f"results[].acl_gate.{leaf}",
            "mcp_field": f"results[].acl_gate.{leaf}",
        }
        for leaf in _EXPLAIN_ACL_GATE_LEAVES
    ]
    + [
        {"result_field": f"near_misses[].{leaf}", "rest_field": f"near_misses[].{leaf}", "mcp_field": f"near_misses[].{leaf}"}
        for leaf in _EXPLAIN_CANDIDATE_LEAVES
    ]
    + [
        {"result_field": f"routing.{leaf}", "rest_field": f"routing.{leaf}", "mcp_field": f"routing.{leaf}"}
        for leaf in _EXPLAIN_ROUTING_LEAVES
    ]
    + [{"result_field": field, "rest_field": field, "mcp_field": field} for field in _EXPLAIN_DERIVED_FIELDS]
    + [
        {"result_field": path, "waived_surfaces": ["rest", "mcp"], "waiver_reason": reason}
        for path, reason in _EXPLAIN_SERVICE_ONLY
    ]
)


# ---------------------------------------------------------------------------
# Route (plan C10 of the route slice): its own tables, same shape. Two request fields (``slots`` is the CLI's ``--slots``) and
# four response leaves, no waiver on any surface. The MCP tool returns REST's ``RouteResponse``, so the REST and MCP names are
# identical.
# ---------------------------------------------------------------------------

_ROUTE_REQUEST_FIELDS = (
    ("query", "query", "query", "query"),
    ("slots", "slots", "slots", "--slots"),
)

ROUTE_REQUEST_FIELD_MAPPINGS = [
    {"command_field": command, "rest_field": rest, "mcp_param": mcp, "cli_option": cli}
    for command, rest, mcp, cli in _ROUTE_REQUEST_FIELDS
]

_ROUTE_RESPONSE_LEAVES = ("pre_context", "pinned_names", "routable_names", "decomposer_invoked")

ROUTE_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": leaf, "rest_field": leaf, "mcp_field": leaf} for leaf in _ROUTE_RESPONSE_LEAVES
]


# ---------------------------------------------------------------------------
# Jobs (plan C9 of the jobs slice): list and get are two operations, so two request tables, two response tables and two
# exemption dicts, each exemption with its reason. No field-level waiver on any surface. The MCP tools return REST's
# ``JobListResponse`` and ``JobResponse``, so the REST and MCP names are identical. ``TRANSPORT_EXEMPTIONS`` above stays as is.
# ---------------------------------------------------------------------------

# CLI options that map to no request field, per operation (names only, as ``TRANSPORT_EXEMPTIONS``; the reason is the comment).
_JOBS_TRANSPORT_OPTIONS = [
    "--json",  # output format of the CLI (the REST body as JSON or the text table); the transport option the other slices exempt too
    "--api-url",  # where the CLI sends the request; transport
    "--api-key",  # how the CLI authenticates; transport
]

JOBS_LIST_TRANSPORT_EXEMPTIONS = {"cli_options": _JOBS_TRANSPORT_OPTIONS}
JOBS_GET_TRANSPORT_EXEMPTIONS = {
    "cli_options": [
        *_JOBS_TRANSPORT_OPTIONS,
        "--wait",  # a CLI loop over GET /jobs/{id}; a blocking wait on REST or MCP is out of scope, agents poll get_job
        "--timeout",  # bounds that CLI loop only (meaningful with --wait)
    ]
}

_JOBS_LIST_REQUEST_FIELDS = (
    ("status", "status", "status", "--status"),
    ("kind", "kind", "kind", "--kind"),
    ("source", "source", "source", "--source"),
    ("limit", "limit", "limit", "--limit"),
    ("cursor", "cursor", "cursor", "--cursor"),
)

JOBS_LIST_REQUEST_FIELD_MAPPINGS = [
    {"command_field": command, "rest_field": rest, "mcp_param": mcp, "cli_option": cli}
    for command, rest, mcp, cli in _JOBS_LIST_REQUEST_FIELDS
]

JOBS_GET_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "job_id", "rest_field": "job_id", "mcp_param": "job_id", "cli_option": "job_id"},
]

# The 18 keys the render's ``job_to_dict`` puts on the wire for one job (not the domain ``IngestJob``, which also carries
# off-wire fields such as ``ingest_options``).
_JOB_RESPONSE_LEAVES = (
    "job_id",
    "status",
    "created_at",
    "updated_at",
    "result",
    "error",
    "namespace",
    "progress",
    "source",
    "source_path",
    "collection",
    "retry_count",
    "output_path",
    "archive_path",
    "kind",
    "migrations_applied",
    "backup_confirmed",
    "job_type",
)
_JOBS_PAGE_FIELDS = ("next_cursor", "total")

JOBS_GET_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": leaf, "rest_field": leaf, "mcp_field": leaf} for leaf in _JOB_RESPONSE_LEAVES
]

JOBS_LIST_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": f"items[].{leaf}", "rest_field": f"items[].{leaf}", "mcp_field": f"items[].{leaf}"}
    for leaf in _JOB_RESPONSE_LEAVES
] + [{"result_field": field, "rest_field": field, "mcp_field": field} for field in _JOBS_PAGE_FIELDS]


# ---------------------------------------------------------------------------
# Jobs resume and cancel (plan C9 of the job resume and cancel slice): two more operations on the one job. Each has its own
# request table, response table and exemption dict. ``job_id`` is the only request field, on every surface (the REST path
# parameter, the MCP tool input, the CLI argument); the response is the same 18 leaves as ``get``. No field-level waiver.
# ---------------------------------------------------------------------------

# The CLI options that map to no request field, each with its reason (the same five on both commands).
_JOBS_CONTROL_CLI_OPTION_EXEMPTION_REASONS = {
    "--json": "output format of the CLI (the REST body as JSON or the text detail); a transport option the other slices exempt too",
    "--api-url": "where the CLI sends the request; transport",
    "--api-key": "how the CLI authenticates; transport",
    "--wait": "a CLI loop over GET /jobs/{id} after the call; a blocking wait on REST or MCP is out of scope, agents poll get_job",
    "--timeout": "bounds that CLI loop only (meaningful with --wait)",
}
JOBS_RESUME_CLI_OPTION_EXEMPTION_REASONS = dict(_JOBS_CONTROL_CLI_OPTION_EXEMPTION_REASONS)
JOBS_CANCEL_CLI_OPTION_EXEMPTION_REASONS = dict(_JOBS_CONTROL_CLI_OPTION_EXEMPTION_REASONS)

JOBS_RESUME_TRANSPORT_EXEMPTIONS = {"cli_options": list(JOBS_RESUME_CLI_OPTION_EXEMPTION_REASONS)}
JOBS_CANCEL_TRANSPORT_EXEMPTIONS = {"cli_options": list(JOBS_CANCEL_CLI_OPTION_EXEMPTION_REASONS)}

JOBS_RESUME_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "job_id", "rest_field": "job_id", "mcp_param": "job_id", "cli_option": "job_id"},
]
JOBS_CANCEL_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "job_id", "rest_field": "job_id", "mcp_param": "job_id", "cli_option": "job_id"},
]

JOBS_RESUME_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": leaf, "rest_field": leaf, "mcp_field": leaf} for leaf in _JOB_RESPONSE_LEAVES
]
JOBS_CANCEL_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": leaf, "rest_field": leaf, "mcp_field": leaf} for leaf in _JOB_RESPONSE_LEAVES
]


# ---------------------------------------------------------------------------
# Keys (plan C9 of the keys slice): four operations on the key resource (create, list, revoke, rotate). Each has its own request
# table, response table and exemption dict, each exemption with its reason. No field-level waiver on any surface. The MCP tools
# return REST's response models, so the REST and MCP names are identical; the CLI-side names that differ are ``--expires`` for
# ``expires_at`` and ``--grace`` for ``grace_seconds``, and ``--admin`` is the flag for ``admin``.
# ---------------------------------------------------------------------------

# The CLI options that map to no request field, each with its reason (the same three on all four commands, plus ``--yes`` on revoke).
_KEYS_CLI_OPTION_EXEMPTION_REASONS = {
    "--json": "output format of the CLI (the REST body as JSON or the text rendering); a transport option the other slices exempt too",
    "--api-url": "where the CLI sends the request; transport",
    "--api-key": "how the CLI authenticates; transport",
}


def _keys_request_rows(fields: tuple[tuple[str, str, str, str], ...]) -> list[dict[str, str]]:
    """One request row per ``(command field, REST field, MCP param, CLI option)`` tuple."""
    return [
        {"command_field": command, "rest_field": rest, "mcp_param": mcp, "cli_option": cli} for command, rest, mcp, cli in fields
    ]


def _keys_response_rows(leaves: tuple[str, ...], result_prefix: str = "", wire_prefix: str = "") -> list[dict[str, str]]:
    """One response row per leaf: its name under *result_prefix* in the outcome and under *wire_prefix* on REST and MCP."""
    return [
        {"result_field": f"{result_prefix}{leaf}", "rest_field": f"{wire_prefix}{leaf}", "mcp_field": f"{wire_prefix}{leaf}"}
        for leaf in leaves
    ]


KEYS_CREATE_CLI_OPTION_EXEMPTION_REASONS = dict(_KEYS_CLI_OPTION_EXEMPTION_REASONS)
KEYS_LIST_CLI_OPTION_EXEMPTION_REASONS = dict(_KEYS_CLI_OPTION_EXEMPTION_REASONS)
KEYS_REVOKE_CLI_OPTION_EXEMPTION_REASONS = {
    **_KEYS_CLI_OPTION_EXEMPTION_REASONS,
    "--yes": "a confirmation prompt of the CLI, not a command field; REST and MCP act on the call itself, with no prompt to skip",
}
KEYS_ROTATE_CLI_OPTION_EXEMPTION_REASONS = dict(_KEYS_CLI_OPTION_EXEMPTION_REASONS)

KEYS_CREATE_TRANSPORT_EXEMPTIONS = {"cli_options": list(KEYS_CREATE_CLI_OPTION_EXEMPTION_REASONS)}
KEYS_LIST_TRANSPORT_EXEMPTIONS = {"cli_options": list(KEYS_LIST_CLI_OPTION_EXEMPTION_REASONS)}
KEYS_REVOKE_TRANSPORT_EXEMPTIONS = {"cli_options": list(KEYS_REVOKE_CLI_OPTION_EXEMPTION_REASONS)}
KEYS_ROTATE_TRANSPORT_EXEMPTIONS = {"cli_options": list(KEYS_ROTATE_CLI_OPTION_EXEMPTION_REASONS)}

KEYS_CREATE_REQUEST_FIELD_MAPPINGS = _keys_request_rows(
    (
        ("namespace", "namespace", "namespace", "--namespace"),
        ("label", "label", "label", "--label"),
        ("expires_at", "expires_at", "expires_at", "--expires"),
        ("admin", "admin", "admin", "--admin"),
    )
)
KEYS_LIST_REQUEST_FIELD_MAPPINGS = _keys_request_rows(
    (
        ("status", "status", "status", "--status"),
        ("namespace", "namespace", "namespace", "--namespace"),
    )
)
KEYS_REVOKE_REQUEST_FIELD_MAPPINGS = _keys_request_rows((("key_id", "key_id", "key_id", "key_id"),))
KEYS_ROTATE_REQUEST_FIELD_MAPPINGS = _keys_request_rows((("grace_seconds", "grace_seconds", "grace_seconds", "--grace"),))

# The key leaves of one ``KeyView``: nested under ``key`` in the create outcome (flat ``id``, ``namespace``, ... on the wire) and
# under ``keys[]`` in the list outcome (``keys[].id``, ... on the wire).
_KEY_VIEW_LEAVES = ("id", "namespace", "label", "created_at", "expires_at", "status", "admin")

KEYS_CREATE_RESPONSE_FIELD_MAPPINGS = _keys_response_rows(_KEY_VIEW_LEAVES, result_prefix="key.") + _keys_response_rows(("token",))
KEYS_LIST_RESPONSE_FIELD_MAPPINGS = _keys_response_rows(_KEY_VIEW_LEAVES, "keys[].", "keys[].") + _keys_response_rows(
    ("hidden_revoked_count",)
)
# ``status`` is a fixed leaf of the revoke and rotate responses (``revoked``, ``active``): the render sets it, the outcome has no field.
KEYS_REVOKE_RESPONSE_FIELD_MAPPINGS = _keys_response_rows(("id", "status"))
KEYS_ROTATE_RESPONSE_FIELD_MAPPINGS = _keys_response_rows(
    ("new_key_id", "token", "status", "old_key_id", "old_key_expires_at", "old_key_status")
)


# ---------------------------------------------------------------------------
# Collection list (plan C2 of the list collections slice): one entry, response only. REST and the MCP tool carry the same
# names as the service record; the CLI's ``--json`` prints the REST body. No field-level waiver.
# ---------------------------------------------------------------------------

COLLECTIONS_LIST_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": field, "rest_field": field, "mcp_field": field}
    for field in (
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
    )
]

# ---------------------------------------------------------------------------
# Collection detail (S9): the list entry's fields and six more, on REST's ``CollectionDetail``, which the MCP
# ``get_collection_meta`` tool also answers, under the same names as the service record. No field-level waiver.
# ---------------------------------------------------------------------------

COLLECTION_DETAIL_RESPONSE_FIELD_MAPPINGS = [
    *COLLECTIONS_LIST_RESPONSE_FIELD_MAPPINGS,
    *(
        {"result_field": field, "rest_field": field, "mcp_field": field}
        for field in (
            "reindex_job_id",
            "centroid_present",
            "acl_protected_count",
            "acl_open_count",
            "default_ttl_seconds",
            "schema_version",
        )
    ),
]


# ---------------------------------------------------------------------------
# Collection update (roadmap S13): one operation, request rows only; the response is the collection detail, so it is compared
# with ``COLLECTION_DETAIL_RESPONSE_FIELD_MAPPINGS``. The REST ``name`` path parameter, the MCP ``collection_name`` and the
# CLI ``collection_name`` argument fill ``collection``. The CLI needs two options for the expiry: ``--default-ttl`` sets it,
# ``--no-default-ttl`` sends the ``null`` that removes it. No field-level waiver.
# ---------------------------------------------------------------------------

# Exempt: ``--json`` only picks the output format; ``--api-url`` and ``--api-key`` say how the CLI reaches the server.
COLLECTION_UPDATE_TRANSPORT_EXEMPTIONS = {"cli_options": ["--json", "--api-url", "--api-key"]}

COLLECTION_UPDATE_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "name", "mcp_param": "collection_name", "cli_option": "collection_name"},
    {"command_field": "embedding_model", "rest_field": "embedding_model", "mcp_param": "embedding_model", "cli_option": "--model"},
    {
        "command_field": "default_ttl_seconds",
        "rest_field": "default_ttl_seconds",
        "mcp_param": "default_ttl_seconds",
        "cli_option": ["--default-ttl", "--no-default-ttl"],
    },
]


# ---------------------------------------------------------------------------
# Documents list (roadmap S10): one operation, request and response rows. The REST ``name`` path parameter and the CLI
# ``name`` argument fill ``collection``. No field-level waiver.
# ---------------------------------------------------------------------------

DOCUMENTS_LIST_TRANSPORT_EXEMPTIONS = {"cli_options": ["--json", "--api-url", "--api-key"]}

DOCUMENTS_LIST_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "name", "mcp_param": "collection", "cli_option": "name"},
    {"command_field": "limit", "rest_field": "limit", "mcp_param": "limit", "cli_option": "--limit"},
    {"command_field": "cursor", "rest_field": "cursor", "mcp_param": "cursor", "cli_option": "--cursor"},
]

DOCUMENTS_LIST_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": field, "rest_field": field, "mcp_field": field}
    for field in (
        "items[].doc_id",
        "items[].source_path",
        "items[].chunk_count",
        "items[].indexed_at",
        "items[].scopes",
        "next_cursor",
        "total",
    )
]


# ---------------------------------------------------------------------------
# Documents delete (roadmap S11): one operation, request and response rows. The REST ``name`` path parameter fills
# ``collection``. No field-level waiver.
# ---------------------------------------------------------------------------

DOCUMENTS_DELETE_TRANSPORT_EXEMPTIONS = {"cli_options": ["--json", "--api-url", "--api-key"]}

DOCUMENTS_DELETE_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "name", "mcp_param": "collection", "cli_option": "collection"},
    {"command_field": "doc_id", "rest_field": "doc_id", "mcp_param": "doc_id", "cli_option": "doc_id"},
]

DOCUMENTS_DELETE_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": "deleted", "rest_field": "deleted", "mcp_field": "deleted"},
]


# ---------------------------------------------------------------------------
# Documents expiring list (roadmap S12): one operation, request and response rows. The REST ``name`` path parameter and
# the CLI ``collection`` argument fill ``collection``. No field-level waiver.
# ---------------------------------------------------------------------------

# Exempt: ``--json`` only picks the output format; ``--api-url`` and ``--api-key`` say how the CLI reaches the server.
DOCUMENTS_EXPIRING_TRANSPORT_EXEMPTIONS = {"cli_options": ["--json", "--api-url", "--api-key"]}

DOCUMENTS_EXPIRING_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "name", "mcp_param": "collection", "cli_option": "collection"},
    {"command_field": "within_hours", "rest_field": "within_hours", "mcp_param": "within_hours", "cli_option": "--within-hours"},
    {"command_field": "limit", "rest_field": "limit", "mcp_param": "limit", "cli_option": "--limit"},
    {"command_field": "cursor", "rest_field": "cursor", "mcp_param": "cursor", "cli_option": "--cursor"},
]

DOCUMENTS_EXPIRING_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": field, "rest_field": field, "mcp_field": field}
    for field in (
        "within_hours",
        "items[].doc_id",
        "items[].source_path",
        "items[].earliest_expires_at",
        "items[].expiring_chunk_count",
        "items[].chunk_count",
        "items[].overdue",
        "next_cursor",
        "total",
    )
]


# ---------------------------------------------------------------------------
# Collection delete (roadmap S14): one operation, request and response rows. The REST ``name`` path parameter and the
# CLI ``name`` argument fill ``collection``. No field-level waiver.
# ---------------------------------------------------------------------------

COLLECTION_DELETE_TRANSPORT_EXEMPTIONS = {"cli_options": ["--json", "--api-url", "--api-key"]}

COLLECTION_DELETE_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "name", "mcp_param": "collection", "cli_option": "name"},
]

COLLECTION_DELETE_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": "name", "rest_field": "name", "mcp_field": "name"},
    {"result_field": "deleted", "rest_field": "deleted", "mcp_field": "deleted"},
]


# ---------------------------------------------------------------------------
# Collection add (roadmap S15): one operation. The answer is the ingest job, the same leaves as ``jobs get``.
# ---------------------------------------------------------------------------

COLLECTION_ADD_CLI_OPTION_EXEMPTION_REASONS = {
    "--json": "output format of the CLI (the REST body as JSON); a transport option the other slices exempt too",
    "--api-url": "where the CLI sends the request; transport",
    "--api-key": "how the CLI authenticates; transport",
    "--wait": "a CLI loop over GET /jobs/{id} after the call; agents poll get_job",
}
COLLECTION_ADD_TRANSPORT_EXEMPTIONS = {"cli_options": list(COLLECTION_ADD_CLI_OPTION_EXEMPTION_REASONS)}

COLLECTION_ADD_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "path", "rest_field": "path", "mcp_param": "path", "cli_option": "path"},
    {"command_field": "embedding_model", "rest_field": "embedding_model", "mcp_param": "embedding_model", "cli_option": "--model"},
    {
        "command_field": "ingested_by",
        "waived_surfaces": ["rest", "mcp", "cli"],
        "waiver_reason": "set by the adapter, not the caller: REST reads the X-Ingested-By header, MCP records mcp",
    },
]

COLLECTION_ADD_RESPONSE_FIELD_MAPPINGS = JOBS_GET_RESPONSE_FIELD_MAPPINGS


# ---------------------------------------------------------------------------
# Metadata reindex (roadmap S18): one operation. The REST ``name`` path parameter and the CLI ``collection_name`` argument fill
# ``collection``; the answer is the job, the same leaves as ``jobs get``.
# ---------------------------------------------------------------------------

METADATA_REINDEX_CLI_OPTION_EXEMPTION_REASONS = dict(COLLECTION_ADD_CLI_OPTION_EXEMPTION_REASONS)
METADATA_REINDEX_TRANSPORT_EXEMPTIONS = {"cli_options": list(METADATA_REINDEX_CLI_OPTION_EXEMPTION_REASONS)}

METADATA_REINDEX_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "name", "mcp_param": "collection", "cli_option": "collection_name"},
    {"command_field": "dry_run", "rest_field": "dry_run", "mcp_param": "dry_run", "cli_option": "--dry-run"},
    {
        "command_field": "normalize_timestamps",
        "rest_field": "normalize_timestamps",
        "mcp_param": "normalize_timestamps",
        "cli_option": "--normalize-timestamps",
    },
]

METADATA_REINDEX_RESPONSE_FIELD_MAPPINGS = JOBS_GET_RESPONSE_FIELD_MAPPINGS


# Reindex (roadmap S17): the same shape, with the collection as the only request field.
REINDEX_TRANSPORT_EXEMPTIONS = METADATA_REINDEX_TRANSPORT_EXEMPTIONS
REINDEX_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "name", "mcp_param": "collection", "cli_option": "collection_name"},
]
REINDEX_RESPONSE_FIELD_MAPPINGS = JOBS_GET_RESPONSE_FIELD_MAPPINGS


# ---------------------------------------------------------------------------
# Ingest (roadmap S16): one command behind POST /ingest, the CLI ``ingest`` and three MCP tools, whose fields are joined here;
# ``INGEST_MCP_TOOL_OMISSIONS`` says what each tool alone does not take. The CLI's ``--documents`` names a file that holds the
# documents and is sent as it is, so it carries both document fields. The result rows compare the per-item report: REST
# answers the job ticket and the job's result lists the items, MCP answers them itself.
# ---------------------------------------------------------------------------

INGEST_CLI_OPTION_EXEMPTION_REASONS = {
    "--wait": "a CLI loop over GET /jobs/{id} after the call; the MCP tools wait by themselves",
    "--api-url": "where the CLI sends the request; transport",
    "--api-key": "how the CLI authenticates; transport",
}
INGEST_TRANSPORT_EXEMPTIONS = {"cli_options": list(INGEST_CLI_OPTION_EXEMPTION_REASONS)}

INGEST_REQUEST_FIELD_MAPPINGS = [
    {"command_field": "collection", "rest_field": "collection", "mcp_param": "collection", "cli_option": "--collection"},
    {"command_field": "path", "rest_field": "path", "mcp_param": "path", "cli_option": "--path"},
    {
        "command_field": "documents[].text",
        "rest_field": "documents[].text",
        "mcp_param": "documents[].text",
        "cli_option": "--documents",
    },
    {
        "command_field": "documents[].source_path",
        "rest_field": "documents[].source_path",
        "mcp_param": "documents[].source_path",
        "cli_option": "--documents",
    },
    {"command_field": "glob_pattern", "rest_field": "glob_pattern", "mcp_param": "glob_pattern", "cli_option": "--glob-pattern"},
    {"command_field": "chunk_ttl_seconds", "rest_field": "chunk_ttl_seconds", "mcp_param": "chunk_ttl_seconds", "cli_option": "--ttl"},
    {"command_field": "chunk_scopes", "rest_field": "chunk_scopes", "mcp_param": "chunk_scopes", "cli_option": "--scope"},
    {
        "command_field": "ingested_by",
        "rest_field": "ingested_by",
        "waived_surfaces": ["mcp", "cli"],
        "waiver_reason": (
            "set by the adapter, not the caller: REST overwrites its body field with the X-Ingested-By header, which the "
            "CLI sends as cli; MCP records mcp"
        ),
    },
    {
        "command_field": "path_kind",
        "waived_surfaces": ["rest", "mcp", "cli"],
        "waiver_reason": "set by the adapter: REST (and so the CLI) any, ingest_file file, ingest_directory directory",
    },
]

# Per tool, the prefixes of the MCP parameter names above that it does not take.
INGEST_MCP_TOOL_OMISSIONS = {
    "ingest_file": ("documents[]", "glob_pattern"),
    "ingest_directory": ("documents[]",),
    "ingest_documents": ("path", "glob_pattern"),
}

INGEST_RESPONSE_FIELD_MAPPINGS = [
    {"result_field": "doc_id", "rest_field": "doc_id", "mcp_field": "doc_id"},
    {"result_field": "source_path", "rest_field": "source_path", "mcp_field": "source_path"},
    {"result_field": "status", "rest_field": "status", "mcp_field": "status"},
    {"result_field": "code", "rest_field": "code", "mcp_field": "code"},
    {"result_field": "error", "rest_field": "error", "mcp_field": "error"},
    {
        "result_field": "warnings",
        "mcp_field": "warnings",
        "waived_surfaces": ["rest"],
        "waiver_reason": "the job result carries one job-wide warnings list, so a warning is not tied to its item",
    },
    {
        "result_field": "chunks_created",
        "mcp_field": "chunks_created",
        "waived_surfaces": ["rest"],
        "waiver_reason": "the job result lists only the items that were not added, which have no chunk count to report",
    },
]
