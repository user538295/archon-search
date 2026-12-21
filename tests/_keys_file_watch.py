"""Observe whether ``keys.json`` was rewritten, from the file alone (no patching of ``KeyStore`` internals).

A store write replaces the file atomically, so the inode, the modification time or the bytes change; a request that
must not write leaves all three as they were.
"""
from __future__ import annotations

from pathlib import Path

_Snapshot = tuple[int, int, int, bytes] | None


class KeysFileWatch:
    """Compares ``keys.json`` with the state captured at construction or at the last :meth:`reset`."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._baseline = self._snapshot()

    def _snapshot(self) -> _Snapshot:
        try:
            stat = self._path.stat()
            data = self._path.read_bytes()
        except FileNotFoundError:
            return None
        return (stat.st_ino, stat.st_mtime_ns, stat.st_size, data)

    def reset(self) -> None:
        """Take the current file state as the one later calls compare against."""
        self._baseline = self._snapshot()

    @property
    def rewritten(self) -> bool:
        """``True`` when the file differs, by inode, modification time or bytes, from the baseline."""
        return self._snapshot() != self._baseline
