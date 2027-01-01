"""The port through which ingest jobs, collection deletes and job tasks reach the server process: ingest slots, the
ingest job task, task tracking and the filesystem watcher.

``services/`` imports nothing from ``server/``, so the application layer declares what it needs here and the server
package implements it.
"""
from __future__ import annotations

from collections.abc import Callable, Coroutine, Generator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import asyncio

    from archon_search.services.ingest_command import ResolvedIngest


class IngestSlot(Protocol):
    """One slot of the server's single ingest admission, shared with ``POST /ingest``."""

    #: True once ``CollectionRuntime.start_tracked`` owns the slot.
    attached: bool

    def release(self) -> None:
        """Give the slot back; a second call does nothing."""

    def release_unless_attached(self) -> None:
        """Release a slot no task took over."""


@dataclass(frozen=True, slots=True)
class JobIngest:
    """One ingest job to run."""

    job_id: str
    namespace: str
    ingest: ResolvedIngest
    #: An add: True. ``POST /ingest`` and a retry: False, so a job whose task ends before its first step stays
    #: PENDING, loads as "never started" and, with ingest options, is retried.
    cancel_if_unstarted: bool


@dataclass(frozen=True, slots=True)
class IngestOutcome:
    """What the background work of an add reads of how its ingest ended."""

    #: The job ended ``DONE``; otherwise ``FAILED`` or ``CANCELLED``.
    done: bool
    #: Resolved paths of the folder files the pipeline finished "ok", also when the job then failed.
    ingested_files: list[str]


class PendingIngest(Protocol):
    """An ingest job, not running yet: awaiting it runs it."""

    def __await__(self) -> Generator[Any, Any, IngestOutcome]:
        """Run the ingest job task; return once the job is terminal.

        It takes a handed collection lock over and releases it, early or by its end, in every case. Cancellation
        propagates.
        """

    def release_unstarted(self) -> None:
        """If this ingest never started, release a handed lock and, with ``cancel_if_unstarted``, cancel the job;
        otherwise do nothing."""


class CollectionRuntime(Protocol):
    """What an ingest job, an add, a delete and a job task need from the server process."""

    def reserve_ingest_slot(self) -> IngestSlot | None:
        """A slot, or ``None`` while ``[ingest].max_concurrent_tasks`` ingest jobs run."""

    def start_tracked(
        self, slot: IngestSlot, work: Coroutine[Any, Any, object], *, ingest: PendingIngest
    ) -> None:
        """Run *work* as a tracked task that owns *slot* until it ends.

        *ingest* is the :meth:`run_ingest` result *work* awaits. If the task ends before *ingest* started, its
        ``release_unstarted`` is called.

        If it raises, *work* never runs: the caller closes it and releases *slot*.
        """

    def start_task(self, job_id: str, work: Coroutine[Any, Any, object], *, on_end: Callable[[], None]) -> None:
        """Run *work*, the body of job *job_id*, as a tracked task.

        *on_end* is called once when the task has ended, however it ended: also when it was cancelled before its first
        step, so that *work* never ran.

        If it raises, *work* never runs and *on_end* is not called: the caller closes *work* and fails the job.
        """

    def run_ingest(
        self, ingest: JobIngest, lock: asyncio.Lock | None, *, collect_files: bool = False
    ) -> PendingIngest:
        """The ingest of *ingest* that takes over the held collection *lock*; it runs when awaited.

        ``None``: no lock was taken (the namespace may not write the collection); the job then fails on the store's own
        ownership check. With *collect_files* the outcome lists the files read; otherwise its list is empty.
        """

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
