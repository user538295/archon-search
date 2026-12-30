"""``CollectionsService.detail`` over a real store: namespaces, live counts and failed reads."""
from __future__ import annotations

from pathlib import Path

import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.progress import IndexingStateStore
from archon_search.services.authz import AuthIdentity
from archon_search.services.collections_service import CollectionStatus
from archon_search.services.container import build_collections_service
from tests.integration.conftest import make_real_pipeline

pytestmark = pytest.mark.integration

DEFAULT = AuthIdentity(namespace="default", admin=False)
ALICE = AuthIdentity(namespace="alice", admin=False)


async def test_detail_realStore_namespacesAndLiveCounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    results = await pipeline.ingest_documents(
        [{"text": f"{stem} document text.", "source_path": f"/virtual/{stem}.txt"} for stem in ("one", "two")],
        "docs",
        embedder=pipeline._global_embedder,
    )
    # Every write path refuses a second owner of a name, so the other namespace's row goes into the table directly.
    await store.update_collection_meta(CollectionMeta(name="shared", namespace="default", description="default row"))
    meta_table = await store._require_connected().open_table("_archon_collection_meta")
    [row] = [r for r in await meta_table.query().to_list() if r["name"] == "shared"]
    await meta_table.add([{**row, "namespace": "alice", "description": "alice row"}])
    state_dir = tmp_path / "state"
    service = build_collections_service(store, state_store=IndexingStateStore(state_dir))

    for caller in (DEFAULT, ALICE):
        record = await service.detail(caller, "shared")
        assert record is not None
        assert (record.namespace, record.description) == (caller.namespace, f"{caller.namespace} row")
    assert await service.detail(ALICE, "docs") is None

    before = await service.detail(DEFAULT, "docs")
    assert before is not None
    assert (before.doc_count, before.acl_protected_count, before.acl_open_count) == (2, 0, before.chunk_count)
    assert before.chunk_count >= 2

    assert await pipeline.delete_document(results[0].doc_id, "docs") > 0
    after = await service.detail(DEFAULT, "docs")
    assert after is not None
    assert after.doc_count == 1
    assert 0 < after.chunk_count < before.chunk_count
    assert after.acl_open_count == after.chunk_count

    async def fail(*args: object, **kwargs: object) -> int:
        raise OSError("count failed")

    monkeypatch.setattr(store, "count_documents", fail)
    state_dir.mkdir(exist_ok=True)
    (state_dir / ".indexing_state.json").write_bytes(b"{not json")
    degraded = await service.detail(DEFAULT, "docs")
    assert degraded is not None
    assert (degraded.doc_count, degraded.chunk_count, degraded.status) == (0, after.chunk_count, CollectionStatus.INDEXED)
