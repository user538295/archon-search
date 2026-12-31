"""The port through which adding and deleting a collection reach the server process: ingest slots, the ingest task,
task tracking and the filesystem watcher.

``services/`` imports nothing from ``server/``, so ``CollectionRegistryService`` declares what it needs here and the
server package implements it.
"""
from __future__ import annotations

from collections.abc import Coroutine, Generator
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


class PendingIngest(Protocol):
    """The first ingest of an added folder, not running yet: awaiting it runs it."""

    def __await__(self) -> Generator[Any, Any, IngestOutcome]:
        """Run the ingest task of ``POST /ingest``; return once the job is terminal.

        It takes the held collection lock over and releases it, early and in every case by its end. Cancellation
        propagates.
        """

    def release_unstarted(self) -> None:
        """Release the held lock and cancel the job if this ingest never started; otherwise do nothing."""


class CollectionRuntime(Protocol):
    """What an add and a delete need from the server process."""

    def reserve_ingest_slot(self) -> IngestSlot | None:
        """A slot, or ``None`` while ``[ingest].max_concurrent_tasks`` ingest jobs run."""

    def start_tracked(
        self, slot: IngestSlot, work: Coroutine[Any, Any, object], *, ingest: PendingIngest
    ) -> None:
        """Run *work* as a tracked task that owns *slot* until it ends.

        *ingest* is the :meth:`run_ingest` result *work* awaits. If the task ends before *ingest* started, the
        collection lock is released and the job cancelled.

        If it raises, *work* never runs: the caller closes it, releases *slot* and takes back the add.
        """

    def run_ingest(self, ingest: AddedFolderIngest, lock: asyncio.Lock) -> PendingIngest:
        """The ingest of *ingest* that takes over the held collection *lock*; it runs when awaited."""

    def watch(self, collection: str, resolved_path: str) -> bool:
        """Record the folder's watch entry with its changes held, without an observer; return at once.

        False, and nothing is recorded, when watching is off, the watcher did not start or the path is not a
        directory.
        """

    async def start_watch(self, collection: str) -> bool:
        """Start the entry's observer off the event loop; False, and the entry is removed, when it cannot start."""

    def release_watch(self, collection: str, *, sync: bool) -> None:
        """End the hold on the entry's changes; with *sync*, run the watcher's sync once. Unknown names are ignored."""

    def unwatch(self, collection: str) -> None:
        """Forget the entry at once and stop its observer off the event loop. Unknown names are ignored."""
