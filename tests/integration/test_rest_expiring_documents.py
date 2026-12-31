"""REST ``GET /collections/{name}/expiring`` (interface-parity 12-DOCS, BE-3): files, window, page size, refusals."""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from archon_search._types import ChunkRecord, normalize_iso_utc
from archon_search.sync import path_to_collection_name
from tests.integration.conftest import make_real_app
from tests.integration.test_list_documents_e2e import _chunks, _doc_id, _seed

pytestmark = pytest.mark.integration

_OTHER_KEY = "a" * 64


def _at(**delta: float) -> str:
    return normalize_iso_utc(datetime.now(UTC) + timedelta(**delta))


def _expiring(path: str, count: int, expires_at: str | None, **kwargs: Any) -> list[ChunkRecord]:
    return [dataclasses.replace(chunk, expires_at=expires_at) for chunk in _chunks(path, count, **kwargs)]


def _get(client, key: str, collection: str, **params: Any):
    return client.get(
        f"/collections/{collection}/expiring", params=params, headers={"Authorization": f"Bearer {key}"}
    )


def test_restExpiring_filesAndWindow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    overdue, soon, later, hidden = _at(hours=-2), _at(hours=1), _at(hours=48), _at(minutes=5)
    part = _at(hours=3)
    # Hidden chunks of a partly visible file, with an earlier date and a smaller path: neither may show.
    part_hidden = [
        dataclasses.replace(chunk, source_path="/a/part.md")
        for chunk in _expiring("/c/part.md", 2, overdue, acl=["team"], start=2)
    ]
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _seed(
            client,
            "files",
            [
                *_expiring("/c/soon.md", 2, soon),
                *_expiring("/c/soon.md", 1, None, start=2),
                *_expiring("/c/overdue.md", 3, overdue),
                *_expiring("/c/later.md", 1, later),
                *_expiring("/c/part.md", 1, part),
                *_expiring("/c/part.md", 1, None, start=1),
                *part_hidden,
                *_expiring("/c/hidden.md", 2, hidden, acl=["team"]),
            ],
        )
        default = _get(client, key, "files")
        wide = _get(client, key, "files", within_hours=72)
        again = _get(client, key, "files", within_hours=72)

    assert default.status_code == 200, default.text
    assert default.json() == {
        "within_hours": 24,
        "items": [
            {
                "doc_id": _doc_id("/c/overdue.md"),
                "source_path": "/c/overdue.md",
                "earliest_expires_at": overdue,
                "expiring_chunk_count": 3,
                "chunk_count": 3,
                "overdue": True,
            },
            {
                "doc_id": _doc_id("/c/soon.md"),
                "source_path": "/c/soon.md",
                "earliest_expires_at": soon,
                "expiring_chunk_count": 2,
                "chunk_count": 3,
                "overdue": False,
            },
            {
                "doc_id": _doc_id("/c/part.md"),
                "source_path": "/c/part.md",
                "earliest_expires_at": part,
                "expiring_chunk_count": 1,
                "chunk_count": 2,
                "overdue": False,
            },
        ],
        "next_cursor": None,
        "total": 3,
    }
    assert wide.json()["within_hours"] == 72
    assert [item["source_path"] for item in wide.json()["items"]] == ["/c/overdue.md", "/c/soon.md", "/c/part.md", "/c/later.md"]
    assert again.json() == wide.json(), "listing removes nothing"


def test_restExpiring_completeBeyondTenThousandChunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S16: the soonest file is stored last, past the 10,000 chunks the chunk-level read stopped at."""
    late, soonest = _at(hours=2), _at(hours=1)
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _seed(client, "big", [*_expiring("/c/big.md", 10_001, late), *_expiring("/c/soonest.md", 1, soonest)])
        response = _get(client, key, "big")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [(item["source_path"], item["chunk_count"]) for item in body["items"]] == [
        ("/c/soonest.md", 1),
        ("/c/big.md", 10_001),
    ]
    assert body["total"] == 2


def test_restExpiring_pageSize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    due = _at(hours=1)
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _seed(client, "paged", [chunk for n in range(52) for chunk in _expiring(f"/c/{n}.md", 1, due)])
        default = _get(client, key, "paged")
        rest = _get(client, key, "paged", cursor=default.json()["next_cursor"])
        one = _get(client, key, "paged", limit=1)
        most = _get(client, key, "paged", limit=200)
        refused = [_get(client, key, "paged", limit=limit) for limit in (0, 201)]

    assert [len(response.json()["items"]) for response in (default, rest, one, most)] == [50, 2, 1, 52]
    assert {response.json()["total"] for response in (default, rest, one, most)} == {52}
    walked = [item["doc_id"] for response in (default, rest) for item in response.json()["items"]]
    assert walked == sorted(_doc_id(f"/c/{n}.md") for n in range(52))
    assert rest.json()["next_cursor"] is None
    for response in refused:
        assert response.status_code == 422, response.text
        assert response.json()["detail"][0]["loc"] == ["query", "limit"]


def test_restExpiring_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    due = _at(hours=1)
    with make_real_app(tmp_path, monkeypatch, namespaces={_OTHER_KEY: "team"}) as (client, _config, key):
        _seed(client, "mine", [chunk for n in range(2) for chunk in _expiring(f"/c/{n}.md", 1, due)])
        first = _get(client, key, "mine", within_hours=72, limit=1).json()
        marker = first["next_cursor"]

        anonymous = client.get("/collections/mine/expiring")
        not_found = {
            name: _get(client, caller, name)
            for name, caller in (("nope", key), ("mine", _OTHER_KEY), ("__bad", key), ("a" * 300, key))
        }
        bounds = [_get(client, key, "mine", within_hours=hours) for hours in (0, 8761)]
        edges = [_get(client, key, "mine", within_hours=hours) for hours in (1, 8760)]
        bad_marker = _get(client, key, "mine", cursor=f"{due}::{_doc_id('/c/0.md')}-000000")
        mismatch = _get(client, key, "mine", within_hours=24, cursor=marker)
        followed = [_get(client, key, "mine", cursor=marker, **window) for window in ({}, {"within_hours": 72})]
        monkeypatch.setattr(
            client.app.state.search_store, "get_collection_meta", AsyncMock(side_effect=OSError("/secret/path"))
        )
        unavailable = _get(client, key, "mine")

    assert anonymous.status_code == 401
    for name, response in not_found.items():
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": f"Collection {name!r} not found"}
    for response in bounds:
        assert response.status_code == 422, response.text
        assert response.json()["detail"][0]["loc"] == ["query", "within_hours"]
    assert [response.status_code for response in edges] == [200, 200]
    assert bad_marker.status_code == 422
    assert bad_marker.json() == {
        "detail": "cursor is not an expiring-list marker; restart the listing without a cursor"
    }
    assert mismatch.status_code == 422
    assert mismatch.json() == {
        "detail": "within_hours differs from the window of the cursor; omit it or restart the listing without a cursor"
    }
    second = sorted((_doc_id(f"/c/{n}.md"), f"/c/{n}.md") for n in range(2))[1][1]
    assert [item["source_path"] for item in first["items"]] != [second]
    for response in followed:
        body = response.json()
        assert (body["within_hours"], [item["source_path"] for item in body["items"]]) == (72, [second])
        assert body["next_cursor"] is None
    assert unavailable.status_code == 503
    assert unavailable.json()["code"] == "metadata_store_error"
    assert "secret" not in unavailable.text


def test_restExpiring_emptyBeforeAndAfterMigrate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "old"
    source.mkdir()
    collection = path_to_collection_name(str(source))
    toml = f'[collections]\ncollections = ["{source!s}"]\n'
    with make_real_app(tmp_path, monkeypatch, toml_content=toml) as (client, _config, key):
        _seed(client, collection, _chunks("/c/old.md", 2))
        store = client.app.state.search_store

        async def make_pre_expiry() -> None:
            table = await store._require_connected().open_table(collection)
            await table.drop_columns(["expires_at", "scopes"])

        client.portal.call(make_pre_expiry)
        before = _get(client, key, collection)
        migrated = client.post(
            f"/collections/{collection}/migrate", json={}, headers={"Authorization": f"Bearer {key}"}
        )
        after = _get(client, key, collection)

    assert migrated.status_code == 200, migrated.text
    assert "migrate_expires_at_and_scopes" in migrated.json()["migrations_applied"]
    empty = {"within_hours": 24, "items": [], "next_cursor": None, "total": 0}
    assert (before.status_code, before.json()) == (200, empty)
    assert (after.status_code, after.json()) == (200, empty)
