"""The pipeline's one-write-per-document lock."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from archon_search.pipeline import SearchPipeline

from .conftest import make_pipeline


async def _hold(
    pipeline: SearchPipeline, collection: str, doc_id: str, entered: asyncio.Event, release: asyncio.Event
) -> None:
    async with pipeline._locked_document(collection, doc_id):
        entered.set()
        await release.wait()


def _start(
    pipeline: SearchPipeline, collection: str, doc_id: str
) -> tuple[asyncio.Task[None], asyncio.Event, asyncio.Event]:
    entered, release = asyncio.Event(), asyncio.Event()
    return asyncio.create_task(_hold(pipeline, collection, doc_id, entered, release)), entered, release


async def _run_until_blocked() -> None:
    """Let every started task run up to the point where it waits."""
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_documentLock_otherDocumentsNotBlocked_entryDroppedWhenIdle() -> None:
    pipeline = make_pipeline(MagicMock())
    holder, holder_in, _ = _start(pipeline, "docs", "a")
    await _run_until_blocked()
    assert holder_in.is_set()

    for collection, doc_id in (("docs", "b"), ("notes", "a")):
        other, other_in, release_other = _start(pipeline, collection, doc_id)
        await _run_until_blocked()
        assert other_in.is_set()
        release_other.set()
        await other

    # The same document waits, in any letter case of the collection; a cancelled waiter leaves the holder's lock.
    abandoned, abandoned_in, _ = _start(pipeline, "DOCS", "a")
    waiter, waiter_in, release_waiter = _start(pipeline, "Docs", "a")
    await _run_until_blocked()
    abandoned.cancel()
    await _run_until_blocked()
    assert not abandoned_in.is_set()
    assert not waiter_in.is_set()

    # A cancelled holder hands over to the waiter, and a later load still finds the waiter's lock.
    holder.cancel()
    await _run_until_blocked()
    assert waiter_in.is_set()
    later, later_in, release_later = _start(pipeline, "docs", "a")
    await _run_until_blocked()
    assert not later_in.is_set()
    release_waiter.set()
    await _run_until_blocked()
    assert later_in.is_set()

    release_later.set()
    await asyncio.gather(waiter, later)
    for cancelled in (holder, abandoned):
        with pytest.raises(asyncio.CancelledError):
            await cancelled
    assert not pipeline._document_locks._entries
