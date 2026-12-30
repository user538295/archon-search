"""MCP-specific Pydantic schemas for all MCP tool return shapes.

Every MCP tool in mcp.py validates its return value through one of these
schemas before serializing to dict. Field exclusions and renames are
handled here via explicit ``from_result()`` classmethods, so that domain
dataclass changes fail loudly at the schema boundary rather than silently
drifting the MCP contract.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from archon_search._types import IngestErrorCode
from archon_search.filters import SearchFilters
from archon_search.server.schemas import AclGateSchema, ContextChunkSchema

if TYPE_CHECKING:
    from archon_search._types import (
        DocumentInfo,
        IngestResult,
        SearchResult,
    )


# ---------------------------------------------------------------------------
# Search response schemas
# ---------------------------------------------------------------------------


class ExcludedCollectionMcpSchema(BaseModel):
    """A collection excluded from a search result (ACL or routing)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    reason: str


class McpSearchResultSchema(BaseModel):
    """The base search result item; the tools return it as :class:`McpSearchToolResultSchema`."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str
    chunk_id: str
    text: str
    score: float
    source_path: str
    file_type: str = ""
    language: str = ""
    indexed_at: str = ""
    updated_at: str = ""
    ingested_by: str = "cli"
    metadata: dict[str, str] = {}
    acl: list[str] | None = None
    collection: str = ""
    reranker_score: float | None = None

    @classmethod
    def from_result(cls, r: SearchResult) -> McpSearchResultSchema:
        return cls(
            doc_id=r.doc_id,
            chunk_id=r.chunk_id,
            text=r.text,
            score=r.score,
            source_path=r.source_path,
            file_type=r.file_type,
            language=r.language,
            indexed_at=r.indexed_at,
            updated_at=r.updated_at,
            ingested_by=r.ingested_by,
            metadata=r.metadata,
            acl=r.acl,
            collection=r.collection,
            reranker_score=r.reranker_score,
        )


class McpSearchToolResultSchema(McpSearchResultSchema):
    """One result item of the ``search`` and ``search_with_context`` tools: the base item plus its per-result ``acl_gate``.

    ``from_result`` is not overridden: the base builds the item, :meth:`from_search_result` adds the gate.
    """

    acl_gate: AclGateSchema | None = None

    @classmethod
    def from_search_result(cls, r: SearchResult, acl_gate: AclGateSchema | None = None) -> McpSearchToolResultSchema:
        base = McpSearchResultSchema.from_result(r)
        return cls(**dict(base), acl_gate=acl_gate)


class McpSearchResponse(BaseModel):
    """Top-level response for the ``search`` MCP tool; its field set equals REST's ``SearchResponse``."""

    model_config = ConfigDict(extra="forbid")

    results: list[McpSearchToolResultSchema]
    acl_filtered: bool
    excluded_collections: list[ExcludedCollectionMcpSchema]
    embedding_model: str = ""
    hyde_applied: bool = False
    rag_fusion_applied: bool = False
    rag_fusion_queries_used: int = 0
    rag_fusion_attempted: bool = False
    expansion_used: bool = False
    expansion_warning: str | None = None
    graph_expansion_applied: bool = False
    applied_filters: SearchFilters | None = None
    ppr_entities_matched: int | None = None


# ---------------------------------------------------------------------------
# Context search schemas
# ---------------------------------------------------------------------------


class McpSearchWithContextItem(BaseModel):
    """One item in the ``search_with_context`` results list: a hit with its neighbouring chunks."""

    model_config = ConfigDict(extra="forbid")

    result: McpSearchToolResultSchema
    context_before: list[ContextChunkSchema]
    context_after: list[ContextChunkSchema]


class McpSearchWithContextResponse(BaseModel):
    """Top-level response for the ``search_with_context`` MCP tool.

    Carries the derived fields of :class:`McpSearchResponse` except ``excluded_collections``,
    ``graph_expansion_applied`` and ``ppr_entities_matched``, which only multi-collection and graph searches set.
    """

    model_config = ConfigDict(extra="forbid")

    results: list[McpSearchWithContextItem]
    acl_filtered: bool
    embedding_model: str = ""
    hyde_applied: bool = False
    rag_fusion_applied: bool = False
    rag_fusion_queries_used: int = 0
    rag_fusion_attempted: bool = False
    expansion_used: bool = False
    expansion_warning: str | None = None
    applied_filters: SearchFilters | None = None


# ---------------------------------------------------------------------------
# Ingest, document, and delete schemas
# ---------------------------------------------------------------------------


class IngestResultSchema(BaseModel):
    """``IngestResult`` with ``needs_recompute`` excluded."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str
    chunks_created: int
    status: str
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)
    code: IngestErrorCode | None = None

    @classmethod
    def from_result(cls, r: IngestResult) -> IngestResultSchema:
        return cls(
            doc_id=r.doc_id,
            chunks_created=r.chunks_created,
            status=r.status,
            error=r.error,
            warnings=r.warnings,
            code=r.code,
        )


class DocumentInfoSchema(BaseModel):
    """All public ``DocumentInfo`` fields."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str
    source_path: str
    chunk_count: int
    indexed_at: str
    scopes: list[str] = []

    @classmethod
    def from_result(cls, r: DocumentInfo) -> DocumentInfoSchema:
        return cls(
            doc_id=r.doc_id,
            source_path=r.source_path,
            chunk_count=r.chunk_count,
            indexed_at=r.indexed_at,
            scopes=r.scopes,
        )


class DeleteDocumentSchema(BaseModel):
    """Response shape for the ``delete_document`` MCP tool."""

    model_config = ConfigDict(extra="forbid")

    deleted: int
