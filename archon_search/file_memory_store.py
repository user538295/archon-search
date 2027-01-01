"""What the store remembers of a file that has no chunks to carry it: its tags and expiry date.

One row per ``(collection, doc_id)`` of the internal table ``_archon_file_memory``, owned by ``SearchStore``. A file
that cleanup removed, or whose re-read failed after its old chunks were deleted, is read again with these values.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from archon_search.store_filters import _where_eq, _where_in

if TYPE_CHECKING:
    import lancedb

logger = logging.getLogger(__name__)

FILE_MEMORY_TABLE = "_archon_file_memory"


@dataclass(frozen=True)
class FileMemory:
    """The tags, expiry date and file time (``updated_at``) of a file as it was last read."""

    scopes: list[str] | None
    expires_at: str | None
    updated_at: str


def memories_of_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, FileMemory]:
    """The memory of each document among chunk *rows*; rows that disagree keep the earliest expiry date.

    A column the table does not have is absent from the rows and reads as None.
    """
    by_doc: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        by_doc.setdefault(row["doc_id"], []).append(row)
    return {
        doc_id: FileMemory(
            scopes=next((list(r["scopes"]) for r in doc_rows if r.get("scopes")), None),
            # Stored dates are fixed-width (``normalize_iso_utc``), so the smallest string is the earliest.
            expires_at=min((r["expires_at"] for r in doc_rows if r.get("expires_at")), default=None),
            updated_at=doc_rows[0].get("updated_at") or "",
        )
        for doc_id, doc_rows in by_doc.items()
    }


def _schema() -> Any:
    import pyarrow as pa

    return pa.schema(
        [
            pa.field("collection", pa.utf8()),
            pa.field("doc_id", pa.utf8()),
            pa.field("scopes", pa.list_(pa.utf8())),
            pa.field("expires_at", pa.utf8()),
            pa.field("updated_at", pa.utf8()),
        ]
    )


class FileMemoryTable:
    """Reads and writes ``_archon_file_memory``. Collection names are compared case-insensitively.

    The table is created by the first row written; until then every read finds nothing.
    """

    def __init__(self, connection: Callable[[], lancedb.AsyncConnection]) -> None:
        self._connection = connection
        self._write_lock = asyncio.Lock()

    async def _open(self) -> lancedb.AsyncTable | None:
        try:
            return await self._connection().open_table(FILE_MEMORY_TABLE)
        except ValueError:
            return None

    async def remember(self, collection: str, memories: Mapping[str, FileMemory]) -> None:
        """Write the rows of *memories* (``doc_id`` to memory) in one commit, replacing those the documents had."""
        if not memories:
            return
        import pyarrow as pa

        key = collection.casefold()
        rows = pa.Table.from_pylist(
            [
                {
                    "collection": key,
                    "doc_id": doc_id,
                    "scopes": memory.scopes,
                    "expires_at": memory.expires_at,
                    "updated_at": memory.updated_at,
                }
                for doc_id, memory in memories.items()
            ],
            schema=_schema(),
        )
        async with self._write_lock:
            table = await self._connection().create_table(FILE_MEMORY_TABLE, schema=_schema(), exist_ok=True)
            await (
                table.merge_insert(["collection", "doc_id"])
                .when_matched_update_all()
                .when_not_matched_insert_all()
                .execute(rows)
            )

    async def recall(self, collection: str, doc_id: str) -> FileMemory | None:
        table = await self._open()
        if table is None:
            return None
        predicate = _where_eq("collection", collection.casefold()) + " AND " + _where_in("doc_id", [doc_id])
        rows = await table.query().where(predicate).to_list()
        if not rows:
            return None
        row = rows[0]
        return FileMemory(row["scopes"], row["expires_at"], row["updated_at"])

    async def forget(self, collection: str, doc_id: str) -> None:
        await self._delete(_where_eq("collection", collection.casefold()) + " AND " + _where_eq("doc_id", doc_id))

    async def forget_collection(self, collection: str) -> None:
        await self._delete(_where_eq("collection", collection.casefold()))

    async def _delete(self, predicate: str) -> None:
        """Delete the matching rows. A failure is logged, not raised: forgetting is auxiliary to every write and
        delete that asks for it, and a stale row does nothing while the file has chunks."""
        try:
            async with self._write_lock:
                table = await self._open()
                # Counted first: a delete that matches nothing would still commit a table version.
                if table is not None and await table.count_rows(predicate):
                    await table.delete(predicate)
        except Exception:
            logger.warning("Could not forget remembered tags and expiry dates", exc_info=True)
