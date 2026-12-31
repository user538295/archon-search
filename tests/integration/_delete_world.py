"""The real-app world of the REST document-delete tests (BE-5, BE-6)."""
from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import pytest

from tests.integration.conftest import ingest_doc, make_real_app

COLLECTION = "be5docs"
LONG_TEXT = "alpha paragraph about lighthouses and harbours.\n\n" * 200


@dataclass
class World:
    client: Any
    key: str
    alpha: str
    beta: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    def delete(self, doc_id: str, collection: str = COLLECTION, headers: dict[str, str] | None = None):
        url = f"/collections/{collection}/documents/{quote(doc_id, safe='')}"
        return self.client.delete(url, headers=self.headers if headers is None else headers)

    def listed(self) -> dict[str, int]:
        """``doc_id`` → chunk count, as the list answers."""
        response = self.client.get(f"/collections/{COLLECTION}/documents", headers=self.headers)
        assert response.status_code == 200, response.text
        return {item["doc_id"]: item["chunk_count"] for item in response.json()["items"]}

    def searched(self) -> set[str]:
        response = self.client.post(
            "/search", json={"query": "lighthouses", "collection": COLLECTION, "top_k": 50}, headers=self.headers
        )
        assert response.status_code == 200, response.text
        return {result["doc_id"] for result in response.json()["results"]}

    def counts(self) -> tuple[int, int]:
        response = self.client.get(f"/collections/{COLLECTION}", headers=self.headers)
        assert response.status_code == 200, response.text
        body = response.json()
        return body["doc_count"], body["chunk_count"]


@pytest.fixture(name="world")
def world_fixture(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    """A real app where the non-admin key of ``ns-a`` owns two documents, ``alpha`` of several chunks."""
    key = secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, namespaces={key: "ns-a"}) as (client, _cfg, _admin):
        result = World(client, key, "", "")
        ingest_doc(client, COLLECTION, LONG_TEXT, "/notes/alpha.md", api_key=key)
        [result.alpha] = result.listed()
        ingest_doc(client, COLLECTION, "beta text about lighthouses", "/notes/beta.md", api_key=key)
        [result.beta] = result.listed().keys() - {result.alpha}
        yield result
