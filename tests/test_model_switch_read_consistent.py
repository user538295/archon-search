"""``ModelSwitchStore.read_consistent``: a read never spans a switch (S17 BE-14, contract C3)."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from archon_search.model_switch_store import ModelSwitchStore


def _switch(switches: ModelSwitchStore, collection: str) -> None:
    """A whole switch of *collection*, start to end."""
    with switches._running(collection):
        pass


async def test_readConsistent_waitsOutSwitch_rerunsCrossedRead() -> None:
    switches = ModelSwitchStore(MagicMock())
    reads: list[int] = []

    async def read() -> int:
        reads.append(switches.switch_sequence("col"))
        if len(reads) == 1:
            _switch(switches, "COL")  # names are one collection whatever their case
        return len(reads)

    with switches._running("col"):
        task = asyncio.create_task(switches.read_consistent("col", read))
        for _ in range(5):
            await asyncio.sleep(0)
        assert reads == []  # nothing is read while the switch runs

    assert await task == 2
    assert reads == [2, 4]


async def test_readConsistent_crossedReadFailed_rerun_uncrossedFailureRaisedOnce() -> None:
    switches = ModelSwitchStore(MagicMock())
    reads = 0

    async def crossed_then_ok() -> str:
        nonlocal reads
        reads += 1
        if reads == 1:
            _switch(switches, "col")
            raise ValueError("half-switched table")
        return "ok"

    assert await switches.read_consistent("col", crossed_then_ok) == "ok"
    assert reads == 2

    async def broken() -> str:
        nonlocal reads
        reads += 1
        _switch(switches, "other")  # another collection's switch crosses nothing
        raise ValueError("really broken")

    reads = 0
    with pytest.raises(ValueError, match="really broken"):
        await switches.read_consistent("col", broken)
    assert reads == 1


def test_switchedSince_runningThenOrStartedSince_rowIsStale() -> None:
    switches = ModelSwitchStore(MagicMock())
    idle = switches.switch_sequences()
    assert not switches.switched_since("col", idle)

    with switches._running("col"):
        during = switches.switch_sequences()

    assert switches.switched_since("COL", idle)
    assert switches.switched_since("col", during)  # a row read while it ran may be the old one
    assert not switches.switched_since("col", switches.switch_sequences())
    assert not switches.switched_since("other", idle)


async def test_readConsistentEach_switchOfAnyNamedCollection_rerunsTheRead() -> None:
    switches = ModelSwitchStore(MagicMock())
    reads: list[str] = []

    async def read() -> int:
        reads.append("read")
        if len(reads) <= 2:
            _switch(switches, ("first", "second")[len(reads) - 1])
        return len(reads)

    assert await switches.read_consistent_each(("first", "second"), read) == 3
