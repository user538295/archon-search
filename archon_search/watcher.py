"""archon/rag/watcher.py — filesystem watcher for RAG collections.

Uses watchdog to watch a directory and debounce rapid changes before calling
an async sync callback on the asyncio event loop.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Module-level helper for future exception logging
# ---------------------------------------------------------------------------


def _log_future_exception(future: object) -> None:
    """Done-callback: log at ERROR if the future completed with an exception."""
    if future.cancelled():  # type: ignore[union-attr]
        return
    exc = future.exception()  # type: ignore[union-attr]
    if exc is not None:
        _log.error("Watch-triggered sync raised an exception: %r", exc)


def _never_held() -> bool:
    return False


# ---------------------------------------------------------------------------
# Debounce handler
# ---------------------------------------------------------------------------


class _DebounceHandler(FileSystemEventHandler):
    """FileSystemEventHandler that debounces rapid events per collection."""

    def __init__(
        self,
        async_callback: Callable[[str], Coroutine],
        loop: asyncio.AbstractEventLoop,
        collection_name: str,
        debounce_seconds: float = 5.0,
        is_held: Callable[[], bool] = _never_held,
    ) -> None:
        super().__init__()
        self._is_held = is_held
        self._async_callback = async_callback
        self._loop = loop
        self._collection_name = collection_name
        self._debounce_seconds = debounce_seconds
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Called by watchdog on any filesystem event."""
        if event.is_directory or self._is_held():
            return  # a held change gets no timer, so none can expire after the release

        path = (
            event.dest_path
            if event.event_type == "moved"
            else event.src_path
        )
        _log.debug("Watcher event for collection %r: %s", self._collection_name, path)

        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self._debounce_seconds, self._fire)
            self._timer.start()

    def _fire(self) -> None:
        """Called from the timer thread — submit coroutine to the event loop."""
        with self._lock:
            current_timer = self._timer
        coro = self._async_callback(self._collection_name)
        try:
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
            future.add_done_callback(_log_future_exception)
        except RuntimeError:
            coro.close()
            _log.warning(
                "Event loop closed, skipping watch-triggered sync for %r",
                self._collection_name,
            )
        except BaseException:
            # Close the coroutine to prevent "coroutine never awaited" RuntimeWarning
            # when run_coroutine_threadsafe raises any non-RuntimeError exception.
            # _async_callback is always an async def (type contract), so coro is
            # always a coroutine object here.
            coro.close()
            raise
        finally:
            with self._lock:
                # Only clear if on_any_event hasn't scheduled a new timer during submission
                if self._timer is current_timer:
                    self._timer = None

    def cancel_all(self) -> None:
        """Cancel any pending debounce timer."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None


# ---------------------------------------------------------------------------
# CollectionWatcher
# ---------------------------------------------------------------------------


class CollectionWatcher:
    """Watches a source directory and calls *on_change* when files change."""

    def __init__(
        self,
        collection_name: str,
        source_path: Path,
        on_change: Callable[[str], Coroutine],
        loop: asyncio.AbstractEventLoop,
        debounce_seconds: float = 5.0,
        is_held: Callable[[], bool] = _never_held,
    ) -> None:
        self._is_held = is_held
        self._collection_name = collection_name
        self._source_path = source_path
        self._on_change = on_change
        self._loop = loop
        self._debounce_seconds = debounce_seconds
        self._handler: _DebounceHandler | None = None
        self._observer: Observer | None = None
        # start() and stop() may run in different threads: a stop waits for a start and no start follows a stop.
        self._state_lock = threading.Lock()
        self._stopped = False

    @property
    def source_path(self) -> Path:
        """The watched directory."""
        return self._source_path

    def start(self) -> None:
        """Start watching the source directory; a failure is logged, so check :meth:`is_alive`."""
        with self._state_lock:
            if self._observer is None and not self._stopped:
                self._start_observer()

    def _start_observer(self) -> None:
        handler = _DebounceHandler(
            self._on_change, self._loop, self._collection_name, self._debounce_seconds, self._is_held
        )
        try:
            observer = Observer()
            observer.schedule(handler, str(self._source_path), recursive=True)
            observer.start()
        except Exception as exc:  # noqa: BLE001 — whatever the backend raises, the folder is left unwatched
            _log.warning(
                "Failed to start filesystem observer for collection %r: %s",
                self._collection_name,
                exc,
            )
            return

        self._handler = handler
        self._observer = observer

    def stop(self) -> None:
        """Stop watching for good and clean up resources."""
        with self._state_lock:
            self._stopped = True
            self._stop_observer()

    def _stop_observer(self) -> None:
        if self._handler is not None:
            self._handler.cancel_all()

        if self._observer is not None:
            try:
                self._observer.stop()
            except OSError as exc:
                _log.warning(
                    "OSError while stopping observer for collection %r: %s",
                    self._collection_name,
                    exc,
                )
            # still attempt join even after stop() failure — best-effort cleanup
            try:
                self._observer.join(timeout=5.0)
            except OSError:
                pass

            if self._observer.is_alive():
                _log.warning(
                    "Observer thread did not terminate within 5s for collection %r",
                    self._collection_name,
                )

            self._observer = None

    def is_alive(self) -> bool:
        """Return True if the observer thread is running."""
        observer = self._observer  # a stop in another thread may clear it
        return observer is not None and observer.is_alive()


# ---------------------------------------------------------------------------
# WatcherManager
# ---------------------------------------------------------------------------


class WatcherManager:
    """Manages multiple CollectionWatchers and their lifecycle.

    Holds each watcher's path, so the callback resolves a name when the change happens. A folder watched after startup
    is recorded with its changes held (:meth:`record`), started off the event loop (:meth:`start`) and released
    (:meth:`release`). All methods are called on the event loop.
    """

    def __init__(
        self,
        on_change: Callable[[str], Coroutine],
        loop: asyncio.AbstractEventLoop,
        debounce_seconds: float = 5.0,
    ) -> None:
        self._on_change = on_change
        self._loop = loop
        self._debounce_seconds = debounce_seconds
        self._watchers: dict[str, CollectionWatcher] = {}
        self._held: set[str] = set()  # names whose changes are ignored until released
        self._active_syncs: set[asyncio.Task[None]] = set()
        self._observer_tasks: set[asyncio.Task[None]] = set()  # starts and stops running in threads
        self._pending_stops: dict[asyncio.Task[None], Path] = {}  # the stops among them, with their directory
        self._shutting_down: bool = False

        async def _wrapped_callback(col_name: str) -> None:
            if self._shutting_down or col_name in self._held:
                return
            task: asyncio.Task[None] = asyncio.create_task(on_change(col_name))
            self._active_syncs.add(task)
            try:
                await task
            except Exception as exc:  # noqa: BLE001 — a failed watch-triggered sync is logged and must not kill the watcher callback
                _log.error("Watch-triggered sync for %r raised: %r", col_name, exc)
            finally:
                self._active_syncs.discard(task)

        self._wrapped_callback = _wrapped_callback

    def add(self, collection_name: str, source_path: Path) -> None:
        """Start watching *source_path* for *collection_name*. No-op if already watching."""
        if self._shutting_down:
            return
        if collection_name in self._watchers:
            return
        watcher = self._new_watcher(collection_name, source_path)
        watcher.start()
        self._watchers[collection_name] = watcher

    def record(self, collection_name: str, source_path: Path) -> bool:
        """Record *source_path* for *collection_name* with its changes held, without an observer yet.

        Replaces an entry of the same name. False, and nothing is recorded, at shutdown or when *source_path* is not a
        directory. Returns without waiting, but checks the directory with one ``stat`` on the event loop.
        """
        if self._shutting_down or not source_path.is_dir():
            return False
        self.remove(collection_name)
        self._watchers[collection_name] = self._new_watcher(collection_name, source_path)
        self._held.add(collection_name)
        return True

    async def start(self, collection_name: str) -> bool:
        """Start the observer of a recorded entry off the event loop.

        False when the entry is unknown or was removed meanwhile, at shutdown, and when the observer cannot start (the
        inotify limit), which removes the entry.
        """
        watcher = self._watchers.get(collection_name)
        if watcher is None or self._shutting_down:
            return False
        try:
            # macOS refuses a watch of a directory until the previous one of it is removed ("already scheduled").
            while stops := [task for task, path in self._pending_stops.items() if path == watcher.source_path]:
                await asyncio.wait(stops)
            # Shielded: a cancelled caller cannot cancel the thread, which stop_all() must still wait for.
            await asyncio.shield(self._run_in_thread(watcher.start))
        finally:
            if self._watchers.get(collection_name) is watcher and not watcher.is_alive():
                self.remove(collection_name)
        return not self._shutting_down and self._watchers.get(collection_name) is watcher

    def release(self, collection_name: str, *, sync: bool) -> None:
        """End the hold on the entry's changes; with *sync*, run the change callback once. Unknown names are ignored."""
        if collection_name not in self._watchers:
            return
        self._held.discard(collection_name)
        if sync:
            task = self._loop.create_task(self._wrapped_callback(collection_name))
            self._active_syncs.add(task)
            task.add_done_callback(self._active_syncs.discard)

    def remove(self, collection_name: str) -> None:
        """Forget the entry at once and stop its observer in a thread. Unknown names are ignored."""
        self._held.discard(collection_name)
        watcher = self._watchers.pop(collection_name, None)
        if watcher is not None:
            self._stop_in_thread(watcher)

    def path_of(self, collection_name: str) -> Path | None:
        """Return the directory recorded for *collection_name*, or None."""
        watcher = self._watchers.get(collection_name)
        return None if watcher is None else watcher.source_path

    def _new_watcher(self, collection_name: str, source_path: Path) -> CollectionWatcher:
        return CollectionWatcher(
            collection_name,
            source_path,
            self._wrapped_callback,
            self._loop,
            self._debounce_seconds,
            lambda: collection_name in self._held,
        )

    def _stop_in_thread(self, watcher: CollectionWatcher) -> None:
        task = self._run_in_thread(watcher.stop)
        self._pending_stops[task] = watcher.source_path
        task.add_done_callback(self._pending_stops.pop)

    def _run_in_thread(self, func: Callable[[], None]) -> asyncio.Task[None]:
        task = self._loop.create_task(asyncio.to_thread(func))
        self._observer_tasks.add(task)
        task.add_done_callback(self._observer_task_done)
        return task

    def _observer_task_done(self, task: asyncio.Task[None]) -> None:
        self._observer_tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            _log.warning("Starting or stopping a filesystem observer raised: %r", exc)

    async def stop_all(self) -> None:
        """Stop all watchers, wait for starting and stopping observers and for in-flight syncs."""
        self._shutting_down = True
        for watcher in self._watchers.values():
            self._stop_in_thread(watcher)
        while self._observer_tasks:
            # wait(), not gather(): gather() of finished tasks does not yield, so their callbacks would never run.
            await asyncio.wait(self._observer_tasks)
        if self._active_syncs:
            _, pending = await asyncio.wait(self._active_syncs, timeout=10.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self._watchers.clear()
        self._held.clear()

    def is_watching(self, collection_name: str) -> bool:
        """Return True if *collection_name* has a live watcher."""
        watcher = self._watchers.get(collection_name)
        return watcher is not None and watcher.is_alive()

    def watching_names(self) -> set[str]:
        """Return the set of collection names with live watchers."""
        return {name for name, w in self._watchers.items() if w.is_alive()}
