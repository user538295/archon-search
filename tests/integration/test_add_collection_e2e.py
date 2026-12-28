"""End to end: a folder added beside a same-named one keeps both names across a restart and a sync."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.integration._collection_helpers import (
    add_done,
    collections_toml,
    list_entries,
    make_folder,
    persisting,
)
from tests.integration.conftest import make_real_app, search, wait_for_job_done
from tests.integration.test_collection_add_naming import _meta_rows

pytestmark = pytest.mark.integration


def _assert_names(client: TestClient, key: str, first: str, second: str) -> None:
    entries = list_entries(client)
    assert {name: entry["path"] for name, entry in entries.items()} == {"docs": first, "b_docs": second}
    assert (entries["b_docs"]["searchable"], entries["b_docs"]["doc_count"]) == (True, 1)
    assert (entries["docs"]["searchable"], entries["docs"]["doc_count"]) == (False, 0)
    assert [row.name for row in _meta_rows(client)] == ["b_docs"]
    hits = search(client, "b_docs", "b/docs document text", api_key=key)
    assert [hit["text"].strip() for hit in hits] == ["b/docs document text."]


# Neither is ever stored. A sync lists the empty folder in its manifest too, so only the nonexistent one has its name
# from the name record alone.
@pytest.mark.parametrize("first_exists", [True, False], ids=["empty", "nonexistent"])
def test_e2e_addSameNamedFolder_keepsNamesAfterRestart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_exists: bool
) -> None:
    first = make_folder(tmp_path, "a/docs", create=False)
    if first_exists:
        Path(first).mkdir(parents=True)
    second = make_folder(tmp_path, "b/docs")

    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([first])) as (client, _cfg, key):
        config_path = persisting(client, tmp_path, key)

        assert add_done(client, second) == "b_docs"

        _assert_names(client, key, first, second)

    with make_real_app(tmp_path, monkeypatch, toml_content=config_path.read_text()) as (client, _cfg, key):
        client.headers["Authorization"] = f"Bearer {key}"
        sync = client.post("/sync")
        assert sync.status_code == 202, sync.text
        wait_for_job_done(client, sync.json()["job_id"], what="sync")

        _assert_names(client, key, first, second)
