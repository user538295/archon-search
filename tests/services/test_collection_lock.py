"""The one bounded collection lock wait (``services/collection_lock.py``)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from archon_search import constants
from archon_search.collection_meta import CollectionMeta
from archon_search.services.collection_lock import acquire_collection_lock
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import STORE_SCHEMA_VERSION, SearchStore

_SHORT_LOCK_TIMEOUT_S = 0.01


async def test_lock_timeoutIsStoreBusy_foreignNamespaceTakesNone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", _SHORT_LOCK_TIMEOUT_S)
    store = SearchStore(str(tmp_path / "search"))
    await store.connect()
    try:
        await store.update_collection_meta(
            CollectionMeta(name="docs", namespace="owner", schema_version=STORE_SCHEMA_VERSION)
        )

        # Another namespace gets no lock, so the owner's write is not held up.
        assert await acquire_collection_lock(store, "docs", "intruder") is None
        assert not store.lock_for("docs").locked()

        # Without a namespace there is no ownership check: another namespace's collection is locked too.
        unchecked = await acquire_collection_lock(store, "docs")
        assert unchecked is store.lock_for("docs") and unchecked.locked()
        unchecked.release()

        held = await acquire_collection_lock(store, "docs", "owner")
        assert held is store.lock_for("docs") and held.locked()
        try:
            # With the ownership check and without it: a held lock is STORE_BUSY.
            for namespace in ("owner", None):
                with pytest.raises(ServiceError) as raised:
                    await asyncio.wait_for(acquire_collection_lock(store, "docs", namespace), timeout=5)
                assert raised.value.kind is ServiceErrorKind.STORE_BUSY
        finally:
            held.release()
    finally:
        await store.disconnect()
