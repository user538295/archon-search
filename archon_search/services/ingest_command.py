"""The command and result of an ingest, and the field checks every interface's ingest shares.

Each ``*_problem`` check answers the wire text of the refusal, or ``None``: REST's request model raises it as a field
error and :class:`~archon_search.services.ingest_service.IngestService` as a ``ServiceError``.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from archon_search.constants import (
    INGEST_ALL_FILES_GLOB,
    INGEST_SCOPE_MAX_LEN,
    INGEST_SCOPES_MAX_ITEMS,
    TTL_SECONDS_MAX,
    TTL_SECONDS_MIN,
)

if TYPE_CHECKING:
    from archon_search._types import IngestedBy, IngestErrorCode

PathKind = Literal["any", "file", "directory"]
#: ``(done, total)`` over the files of a folder.
ProgressCallback = Callable[[int, int], Awaitable[None]]
#: Called with each folder file the pipeline finished ``"ok"``, zero-chunk ones included.
FileCallback = Callable[[Path], None]


@dataclass(frozen=True, slots=True)
class IngestDocument:
    """One document sent as text; ``source_path`` is its identity and need not name a file."""

    text: str
    source_path: str


@dataclass(frozen=True, slots=True)
class IngestCommand:
    """One ingest request: exactly one of ``path`` and ``documents``."""

    collection: str
    ingested_by: IngestedBy
    path_kind: PathKind
    path: str | None = None
    documents: list[IngestDocument] | None = None
    glob_pattern: str | None = None
    chunk_ttl_seconds: int | None = None
    chunk_scopes: list[str] | None = None

    def __post_init__(self) -> None:
        # Before any check: a tool's "every file" default is never a pattern to refuse.
        if self.glob_pattern == INGEST_ALL_FILES_GLOB:
            object.__setattr__(self, "glob_pattern", None)


@dataclass(frozen=True, slots=True)
class ResolvedIngest:
    """A command with its paths resolved; ``resolved_path`` is ``None`` for an ingest of documents."""

    command: IngestCommand
    resolved_path: str | None = None


@dataclass(frozen=True, slots=True)
class ItemResult:
    """How the ingest of one file or document ended."""

    #: Empty for an ``invalid_document`` item.
    doc_id: str
    #: As stored.
    source_path: str
    status: Literal["ok", "error"]
    chunks_created: int
    code: IngestErrorCode | None = None
    #: Set when ``status`` is ``"error"``; never repeats ``source_path``.
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


def collection_problem(collection: str) -> str | None:
    return None if collection else "collection must be non-empty"


def chunk_ttl_problem(ttl: int | None) -> str | None:
    # ``True`` is an ``int``: without this it would store chunks that expire after one second.
    if isinstance(ttl, bool):
        return "chunk_ttl_seconds must be an integer, not a boolean"
    if ttl is not None and not (TTL_SECONDS_MIN <= ttl <= TTL_SECONDS_MAX):
        return f"chunk_ttl_seconds must be in [{TTL_SECONDS_MIN}, {TTL_SECONDS_MAX}], got {ttl}"
    return None


def chunk_scopes_problem(scopes: list[str] | None) -> str | None:
    if scopes is None:
        return None
    if len(scopes) > INGEST_SCOPES_MAX_ITEMS:
        return f"chunk_scopes must have at most {INGEST_SCOPES_MAX_ITEMS} items, got {len(scopes)}"
    for scope in scopes:
        if not 1 <= len(scope) <= INGEST_SCOPE_MAX_LEN:
            return f"each scope string must be 1–{INGEST_SCOPE_MAX_LEN} chars; got {len(scope)!r}"
    return None
