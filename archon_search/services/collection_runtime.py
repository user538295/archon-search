"""The port through which adding a collection reaches the server process: ingest slots, the ingest task, task tracking.

``services/`` imports nothing from ``server/``, so ``CollectionRegistryService`` declares what it needs here and the
server package implements it.
"""
from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import asyncio

    from archon_search._types import IngestedBy


class IngestSlot(Protocol):
    """One slot of the server's single ingest admission, shared with ``POST /ingest``."""

    #: True once ``CollectionRuntime.start_tracked`` owns the slot.
    attached: bool

    def release(self) -> None:
        """Give the slot back; a second call does nothing."""

    def release_unless_attached(self) -> None:
        """Release a slot no task took over."""


@dataclass(frozen=True, slots=True)
class AddedFolderIngest:
    """The first ingest of an added folder."""

    job_id: str
    collection: str
    #: As the caller typed it: used in the job's error text.
    submitted_path: str
    resolved_path: str
    ingested_by: IngestedBy
    namespace: str


@dataclass(frozen=True, slots=True)
class IngestOutcome:
    """How the first ingest of an added folder ended."""

    #: The job ended ``DONE``; otherwise ``FAILED`` or ``CANCELLED``.
    done: bool
    #: Resolved paths of the files ingested from a folder, also when the job then failed; no failed or skipped ones.
    ingested_files: list[str]


class CollectionRuntime(Protocol):
    """What an add needs from the server process."""

    def reserve_ingest_slot(self) -> IngestSlot | None:
        """A slot, or ``None`` while ``[ingest].max_concurrent_tasks`` ingest jobs run."""

    def start_tracked(self, slot: IngestSlot, work: Coroutine[Any, Any, object]) -> None:
        """Run *work* as a tracked task that owns *slot* until it ends.

        If it raises, *work* never runs: the caller closes it, releases *slot* and takes back the add.
        """

    async def run_ingest(self, ingest: AddedFolderIngest, lock: asyncio.Lock) -> IngestOutcome:
        """Run the ingest task of ``POST /ingest`` for *ingest*; return once the job is terminal.

        It takes the held collection *lock* over and releases it, early and in every case by its end. Cancellation
        propagates.
        """
