"""End to end (interface-parity 10-DOCS, T-1): the document list of a real app on REST, MCP and ``document list``."""
from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search._types import ChunkRecord, normalize_iso_utc
from archon_search.cli.document import document
from archon_search.collection_meta import CollectionMeta
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration.conftest import make_real_app
from tests.integration.test_mcp_roundtrip_t2 import _mcp_call_tool, _mcp_initialize

pytestmark = pytest.mark.integration

_EMBEDDING_DIM = 384
_INDEXED_AT = "2026-01-02T03:04:05+00:00"
_OTHER_KEY = "a" * 64


def _doc_id(path: str) -> str:
    return hashlib.sha256(path.encode()).hexdigest()


def _chunks(path: str, count: int, *, acl: list[str] | None = None, start: int = 0, scopes: list[str] | None = None):
    """``count`` chunks of the document at ``path``; ``start`` continues the numbering of an earlier call."""
    doc_id = _doc_id(path)
    return [
        ChunkRecord(
            doc_id=doc_id,
            chunk_id=f"{doc_id}-{index:06d}",
            text=f"chunk {index} of {path}",
            vector=[0.0] * _EMBEDDING_DIM,
            source_path=path,
            indexed_at=normalize_iso_utc(datetime.fromisoformat(_INDEXED_AT)),
            acl=acl,
            scopes=scopes,
        )
        for index in range(start, start + count)
    ]


def _at(**delta: float) -> str:
    """The stored form of the moment *delta* away from now."""
    return normalize_iso_utc(datetime.now(UTC) + timedelta(**delta))


def _expiring(path: str, count: int, expires_at: str | None, **kwargs: Any) -> list[ChunkRecord]:
    return [dataclasses.replace(chunk, expires_at=expires_at) for chunk in _chunks(path, count, **kwargs)]


def _seed(client: TestClient, collection: str, chunks: list[ChunkRecord], *, namespace: str = "default") -> None:
    """Store ``chunks`` and the metadata row of ``collection``, on the app's own event loop."""
    store = client.app.state.search_store

    async def seed() -> None:
        await store.ensure_collection(collection, _EMBEDDING_DIM)
        await store.ingest_chunks(collection, chunks, namespace=namespace)
        await store.update_collection_meta(
            CollectionMeta(
                name=collection,
                active_embedding_model="test-model",
                doc_count=len({chunk.doc_id for chunk in chunks}),
                chunk_count=len(chunks),
                namespace=namespace,
            )
        )

    client.portal.call(seed)


@dataclass(frozen=True)
class _Caller:
    """One key's view of the app on the three interfaces."""

    client: TestClient
    cli: CliBridge
    key: str
    session: str


def _page_everywhere(
    caller: _Caller, collection: str, *, limit: int | None = None, cursor: str | None = None
) -> dict[str, Any]:
    """One page, after checking that REST, MCP and ``document list --json`` answer it identically."""
    options = {name: value for name, value in (("limit", limit), ("cursor", cursor)) if value is not None}
    rest = caller.client.get(
        f"/collections/{collection}/documents", params=options, headers={"Authorization": f"Bearer {caller.key}"}
    )
    assert rest.status_code == 200, rest.text
    tool = _mcp_call_tool(
        caller.client, caller.key, caller.session, "list_documents", {"collection": collection, **options}
    )["result"]
    assert not tool.get("isError"), tool
    args = [part for name, value in options.items() for part in (f"--{name}", str(value))]
    printed = caller.cli.invoke(document, ["list", collection, "--json", *args], token=caller.key)
    assert printed.exit_code == 0, printed.output
    page = rest.json()
    assert tool["structuredContent"] == page
    assert json.loads(printed.stdout) == page
    return page


def _walk(caller: _Caller, collection: str, *, limit: int) -> tuple[list[dict[str, Any]], int]:
    """Every item and the common ``total``, following ``next_cursor`` to the end on all three interfaces."""
    items: list[dict[str, Any]] = []
    totals: set[int] = set()
    cursor = None
    while True:
        page = _page_everywhere(caller, collection, limit=limit, cursor=cursor)
        items += page["items"]
        totals.add(page["total"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert len(page["items"]) == limit
        assert len(items) <= page["total"], "the walk does not end"
    (total,) = totals
    return items, total


def test_documents_walkIsCompleteAndEqual(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = [f"/corpus/{number:02d}.md" for number in range(7)]
    assert sorted(paths, key=_doc_id) != paths, "the ids must not happen to sort like the paths"
    counts = {path: 30 + number for number, path in enumerate(paths)}
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _seed(client, "walked", [chunk for path in reversed(paths) for chunk in _chunks(path, counts[path])])
        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            caller = _Caller(client, cli, key, session)
            items, total = _walk(caller, "walked", limit=2)
            whole = _page_everywhere(caller, "walked")
            first = _page_everywhere(caller, "walked", limit=2)
            first_text = cli.invoke(document, ["list", "walked", "--limit", "2"])
            whole_text = cli.invoke(document, ["list", "walked"])

    assert total == len(items) == len(paths)
    assert [item["source_path"] for item in items] == paths
    assert {item["source_path"]: item["chunk_count"] for item in items} == counts
    assert whole == {"items": items, "next_cursor": None, "total": total}

    assert first_text.exit_code == 0, first_text.output
    assert "Showing 2 of 7 documents." in first_text.stdout
    first_lines = first_text.stdout.splitlines()
    assert [line.split()[0] for line in first_lines if line.endswith(".md")] == [item["doc_id"] for item in items[:2]]
    assert f"Next page: --cursor {first['next_cursor']}" in first_lines
    assert whole_text.exit_code == 0, whole_text.output
    assert "Showing 7 of 7 documents." in whole_text.stdout
    assert "Next page:" not in whole_text.stdout
    rows = [line for line in whole_text.stdout.splitlines() if line.endswith(".md")]
    assert [row.split()[0] for row in rows] == [item["doc_id"] for item in items]


def test_documents_realIngestFields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = (tmp_path / "corpus").resolve()
    corpus.mkdir()
    long_file, scoped_file = corpus / "long.md", corpus / "scoped.md"
    long_file.write_text(
        "".join(f"# Section {n}\n\n" + "Retrieval quality depends on chunking. " * 40 + "\n\n" for n in range(12)),
        encoding="utf-8",
    )
    scoped_file.write_text("# Scoped\n\nA short note about retrieval.\n", encoding="utf-8")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        session = _mcp_initialize(client, key)
        ingested: dict[str, tuple[str, int]] = {}
        before = datetime.now(UTC)
        for path, scopes in ((long_file, None), (scoped_file, ["user:alice", "team:red"])):
            arguments: dict[str, Any] = {"path": str(path), "collection": "real"}
            if scopes is not None:
                arguments["chunk_scopes"] = scopes
            result = _mcp_call_tool(client, key, session, "ingest_file", arguments)["result"]
            assert not result.get("isError"), result
            answer = result["structuredContent"]
            ingested[str(path)] = answer["doc_id"], answer["chunks_created"]
        after = datetime.now(UTC)
        with cli_against_app(client, key, monkeypatch) as cli:
            items, total = _walk(_Caller(client, cli, key, session), "real", limit=1)
            text = cli.invoke(document, ["list", "real"])

    assert total == 2
    assert [item["source_path"] for item in items] == [str(long_file), str(scoped_file)]
    long_item, scoped_item = items
    assert ingested[str(long_file)][1] > 1, "the long file must have several chunks"
    for item in items:
        assert set(item) == {"doc_id", "source_path", "chunk_count", "indexed_at", "scopes"}
        assert (item["doc_id"], item["chunk_count"]) == ingested[item["source_path"]]
        assert before <= datetime.fromisoformat(item["indexed_at"]) <= after
    assert long_item["scopes"] == []
    assert sorted(scoped_item["scopes"]) == ["team:red", "user:alice"]
    assert text.exit_code == 0, text.output
    scoped_row = next(line for line in text.stdout.splitlines() if scoped_item["doc_id"] in line)
    assert scoped_row.endswith(f"{scoped_file}  scopes={','.join(scoped_item['scopes'])}")


def test_documents_visibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    never_synced = tmp_path / "corpora" / "later"
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={_OTHER_KEY: "team"}) as (
        client,
        config,
        key,
    ):
        open_path, part_path, hidden_path = "/corpus/open.md", "/corpus/part.md", "/corpus/hidden.md"
        _seed(
            client,
            "mixed",
            _chunks(open_path, 3)
            + _chunks(part_path, 40, acl=["default"], scopes=["user:seen"])
            + _chunks(part_path, 25, acl=["team"], start=40, scopes=["user:unseen"])
            + _chunks(hidden_path, 5, acl=["team"]),
        )
        _seed(client, "theirs", _chunks("/corpus/theirs.md", 1), namespace="team")
        # Configured only after the startup sync, so the folder has no metadata row and no table.
        config.collections = [str(never_synced.resolve())]
        session, team_session = _mcp_initialize(client, key), _mcp_initialize(client, _OTHER_KEY)
        with cli_against_app(client, key, monkeypatch) as cli:
            items, total = _walk(_Caller(client, cli, key, session), "mixed", limit=1)
            empty = _page_everywhere(_Caller(client, cli, key, session), "later")
            theirs = _page_everywhere(_Caller(client, cli, _OTHER_KEY, team_session), "theirs")
            empty_text = cli.invoke(document, ["list", "later"])
            for name, token, mcp_session in (
                ("nowhere", key, session),
                ("theirs", key, session),
                ("later", _OTHER_KEY, team_session),
            ):
                rest = client.get(f"/collections/{name}/documents", headers={"Authorization": f"Bearer {token}"})
                assert rest.status_code == 404, f"{name}: {rest.text}"
                tool = _mcp_call_tool(client, token, mcp_session, "list_documents", {"collection": name})["result"]
                assert tool["structuredContent"]["code"] == "not_found", f"{name}: {tool}"
                printed = cli.invoke(document, ["list", name], token=token)
                assert (printed.exit_code, printed.stdout) == (1, ""), f"{name}: {printed.output}"
                assert f"Collection '{name}' not found." in printed.stderr

    assert (theirs["total"], [item["source_path"] for item in theirs["items"]]) == (1, ["/corpus/theirs.md"])
    assert total == 2
    assert [(item["source_path"], item["chunk_count"], item["scopes"]) for item in items] == [
        (open_path, 3, []),
        (part_path, 40, ["user:seen"]),
    ]
    assert empty == {"items": [], "next_cursor": None, "total": 0}
    assert (empty_text.exit_code, empty_text.stdout) == (0, "No documents found.\n"), empty_text.output
