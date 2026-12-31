"""End to end (interface-parity 11-DOCS, T-1 and T-2): deleting a document of a real app on REST, MCP and ``document delete``."""
from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.document import document
from archon_search.sync import configured_collection_paths
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration._delete_world import LONG_TEXT
from tests.integration.conftest import (
    ingest_doc,
    ingest_file_via_path,
    make_real_app,
    search,
    wait_for_job_done,
)
from tests.integration.test_list_documents_e2e import _chunks, _doc_id, _seed
from tests.integration.test_mcp_roundtrip_t2 import _mcp_call_tool, _mcp_initialize

pytestmark = pytest.mark.integration

_INTERFACES = ("rest", "mcp", "cli")
_DOCUMENT_NOT_FOUND = "Document not found"
_RETURN_NOTE = "The file on disk is kept: a later sync or reindex can add the document again if it is still there."


@dataclass(frozen=True)
class _Caller:
    """One key's view of the app on the three interfaces."""

    client: TestClient
    cli: CliBridge
    key: str
    session: str = ""  # MCP session; empty where the test calls no tool

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    def rest_delete(self, collection: str, doc_id: str) -> tuple[int, dict[str, Any]]:
        url = f"/collections/{quote(collection, safe='')}/documents/{quote(doc_id, safe='')}"
        response = self.client.delete(url, headers=self.headers)
        return response.status_code, response.json()

    def mcp_delete(self, collection: str, doc_id: str) -> dict[str, Any]:
        arguments = {"collection": collection, "doc_id": doc_id}
        result = _mcp_call_tool(self.client, self.key, self.session, "delete_document", arguments)["result"]
        return result["structuredContent"]

    def cli_delete(self, collection: str, doc_id: str, *options: str):
        return self.cli.invoke(document, ["delete", collection, doc_id, *options], token=self.key)

    def delete(self, interface: str, collection: str, doc_id: str) -> int:
        """Delete on *interface*, which must succeed; the removed chunk count."""
        if interface == "rest":
            status, body = self.rest_delete(collection, doc_id)
            assert status == 200, body
        elif interface == "mcp":
            body = self.mcp_delete(collection, doc_id)
        elif interface == "cli":
            printed = self.cli_delete(collection, doc_id, "--json")
            assert (printed.exit_code, printed.stderr) == (0, ""), printed.output
            body = json.loads(printed.stdout)
        else:
            raise ValueError(f"unknown interface {interface!r}")
        assert set(body) == {"deleted"}, body
        return body["deleted"]

    def refused(self, interface: str, collection: str, doc_id: str, detail: str) -> None:
        """Delete on *interface*, which must answer "not found" in the words of *detail*."""
        if interface == "rest":
            assert self.rest_delete(collection, doc_id) == (404, {"detail": detail})
        elif interface == "mcp":
            assert self.mcp_delete(collection, doc_id) == {"error": detail, "code": "not_found"}
        elif interface == "cli":
            printed = self.cli_delete(collection, doc_id)
            assert (printed.exit_code, printed.stdout, printed.stderr) == (1, "", f"Error: {detail}\n")
        else:
            raise ValueError(f"unknown interface {interface!r}")

    def listed(self, collection: str) -> dict[str, int]:
        """``doc_id`` → chunk count, as the list answers."""
        response = self.client.get(f"/collections/{collection}/documents", headers=self.headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == len(body["items"])
        return {item["doc_id"]: item["chunk_count"] for item in body["items"]}

    def searched(self, collection: str) -> set[str]:
        response = self.client.post(
            "/search", json={"query": "lighthouses", "collection": collection, "top_k": 50}, headers=self.headers
        )
        assert response.status_code == 200, response.text
        return {result["doc_id"] for result in response.json()["results"]}

    def counts(self, collection: str) -> tuple[int, int]:
        response = self.client.get(f"/collections/{collection}", headers=self.headers)
        assert response.status_code == 200, response.text
        body = response.json()
        return body["doc_count"], body["chunk_count"]

    def ingest(self, collection: str, name: str, text: str) -> str:
        """Really ingest one document; its ``doc_id``."""
        before = self.listed(collection) if self.exists(collection) else {}
        ingest_doc(self.client, collection, text, f"/notes/{name}.md", api_key=self.key)
        [doc_id] = self.listed(collection).keys() - before.keys()
        return doc_id

    def exists(self, collection: str) -> bool:
        return self.client.get(f"/collections/{collection}", headers=self.headers).status_code == 200


def test_delete_document_on_all_three(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={key: "team"}) as (client, _cfg, _admin):
        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            caller = _Caller(client, cli, key, session)
            doomed = {name: caller.ingest("docs", name, f"{name}: {LONG_TEXT}") for name in _INTERFACES}
            kept = caller.ingest("docs", "kept", "kept text about lighthouses")
            chunks = caller.listed("docs")
            assert min(chunks[doc_id] for doc_id in doomed.values()) > 1
            assert caller.searched("docs") == set(chunks)

            expected = dict(chunks)
            for interface, doc_id in doomed.items():
                documents, total = caller.counts("docs")

                assert caller.delete(interface, "docs", doc_id) == expected.pop(doc_id), interface

                assert caller.listed("docs") == expected
                assert caller.searched("docs") == set(expected)
                assert caller.counts("docs") == (documents - 1, total - chunks[doc_id])
            assert set(expected) == {kept}

            last = caller.ingest("single", "only", "the only text about lighthouses")
            printed = caller.cli_delete("single", last)

            assert (printed.exit_code, printed.stderr) == (0, ""), printed.output
            assert printed.stdout == (
                f"Deleted document {last} from collection 'single' (chunks removed: 1).\n{_RETURN_NOTE}\n"
            )
            assert caller.listed("single") == {}
            assert caller.counts("single") == (0, 0)


def test_delete_document_not_found_on_all_three(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key, other_key = secrets.token_hex(32), secrets.token_hex(32)
    namespaces = {key: "team", other_key: "other"}
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces=namespaces) as (client, _cfg, _admin):
        session, other_session = _mcp_initialize(client, key), _mcp_initialize(client, other_key)
        with cli_against_app(client, key, monkeypatch) as cli:
            caller = _Caller(client, cli, key, session)
            other = _Caller(client, cli, other_key, other_session)
            kept = caller.ingest("docs", "kept", "kept text")
            theirs = other.ingest("theirs", "theirs", "their text")
            gone = {name: caller.ingest("docs", name, f"text of {name}") for name in _INTERFACES}
            for interface, doc_id in gone.items():
                assert caller.delete(interface, "docs", doc_id) == 1

            for name, doc_id in (("nowhere", kept), ("bad name!", kept), ("theirs", theirs)):
                for interface in _INTERFACES:
                    caller.refused(interface, name, doc_id, f"Collection '{name}' not found")

            # A name holding "/" is no REST route at all; MCP and the CLI name it.
            status, _body = caller.rest_delete("bad/name", kept)
            assert status == 404
            for interface in ("mcp", "cli"):
                caller.refused(interface, "bad/name", kept, "Collection 'bad/name' not found")

            for interface, already_deleted in gone.items():
                for doc_id in (_doc_id("/notes/never.md"), already_deleted):
                    caller.refused(interface, "docs", doc_id, _DOCUMENT_NOT_FOUND)

            assert set(caller.listed("docs")) == {kept}
            assert set(other.listed("theirs")) == {theirs}


def test_delete_document_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key, owner_key = secrets.token_hex(32), secrets.token_hex(32)
    hidden_path = "/corpus/hidden.md"
    partly = {name: f"/corpus/{name}.md" for name in _INTERFACES}
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, namespaces={key: "team", owner_key: "other"}
    ) as (client, _cfg, _admin):
        chunks = _chunks(hidden_path, 3, acl=["other"])
        for path in partly.values():
            chunks += _chunks(path, 2, acl=["team"]) + _chunks(path, 4, acl=["other"], start=2)
        _seed(client, "mixed", chunks, namespace="team")
        store = client.app.state.search_store
        hidden = _doc_id(hidden_path)

        def stored() -> int:
            return client.portal.call(store.count_chunks, "mixed", "team")

        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            caller = _Caller(client, cli, key, session)
            assert set(caller.listed("mixed")) == {_doc_id(path) for path in partly.values()}
            counts, total = caller.counts("mixed"), stored()

            for interface in _INTERFACES:
                caller.refused(interface, "mixed", hidden, _DOCUMENT_NOT_FOUND)
            assert (caller.counts("mixed"), stored()) == (counts, total)

            for interface, path in partly.items():
                assert caller.delete(interface, "mixed", _doc_id(path)) == 6, interface

            assert caller.listed("mixed") == {}
            assert stored() == 3, "only the fully hidden document is left, the hidden chunks of the others are gone"


def test_delete_document_admin_reach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    owner_key = secrets.token_hex(32)
    # "sealed": another namespace's documents the admin does not see; "own": hidden ones of the admin's namespace.
    sealed = {name: f"/corpus/sealed-{name}.md" for name in _INTERFACES}
    own = {name: f"/corpus/own-{name}.md" for name in _INTERFACES}
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={owner_key: "team"}) as (
        client,
        _cfg,
        admin_key,
    ):
        _seed(client, "sealed", [c for path in sealed.values() for c in _chunks(path, 2, acl=["team"])], namespace="team")
        _seed(client, "own", [c for path in own.values() for c in _chunks(path, 2, acl=["team"])])
        store = client.app.state.search_store
        session = _mcp_initialize(client, admin_key)
        with cli_against_app(client, admin_key, monkeypatch) as cli:
            admin = _Caller(client, cli, admin_key, session)
            owner = _Caller(client, cli, owner_key)
            theirs = {name: owner.ingest("theirs", name, f"{name}: {LONG_TEXT}") for name in _INTERFACES}
            kept = owner.ingest("theirs", "kept", "kept text about lighthouses")
            remaining = {name: owner.listed(name) for name in ("theirs", "sealed")}
            assert set(remaining["sealed"]) == {_doc_id(path) for path in sealed.values()}
            assert admin.listed("own") == {}

            for interface in _INTERFACES:
                for collection, doc_id in (("theirs", theirs[interface]), ("sealed", _doc_id(sealed[interface]))):
                    documents, total = owner.counts(collection)

                    removed = admin.delete(interface, collection, doc_id)

                    assert removed == remaining[collection].pop(doc_id), (interface, collection)
                    assert owner.listed(collection) == remaining[collection]
                    assert owner.counts(collection) == (documents - 1, total - removed)
                assert owner.searched("theirs") == set(remaining["theirs"])
                assert admin.delete(interface, "own", _doc_id(own[interface])) == 2, interface

            assert set(remaining["theirs"]) == {kept}
            assert client.portal.call(store.count_chunks, "own", "default") == 0
            for collection in ("theirs", "sealed"):
                assert not admin.exists(collection), "nothing is created under the admin's namespace"


def test_delete_document_returns_on_reindex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = (tmp_path / "corpus").resolve()
    folder.mkdir()
    file = folder / "lighthouses.md"
    content = b"# Lighthouses\n\nA note about lighthouses and harbours.\n"
    file.write_bytes(content)
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        config.collections = [str(folder)]  # after startup: no startup sync touches the folder
        [name] = configured_collection_paths(config)
        ingest_file_via_path(client, name, str(file), api_key=key)
        with cli_against_app(client, key, monkeypatch) as cli:
            caller = _Caller(client, cli, key)
            [(doc_id, chunk_count)] = caller.listed(name).items()

            assert caller.delete("cli", name, doc_id) == chunk_count
            assert caller.listed(name) == {}
            assert search(client, name, "lighthouses", api_key=key) == []
            assert file.read_bytes() == content

            job = client.post(f"/collections/{name}/reindex", headers=caller.headers)
            assert job.status_code == 202, job.text
            wait_for_job_done(client, job.json()["job_id"], what="reindex")

            assert caller.listed(name) == {doc_id: chunk_count}
            assert caller.searched(name) == {doc_id}
            assert file.read_bytes() == content
