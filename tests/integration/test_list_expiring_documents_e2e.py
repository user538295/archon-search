"""End to end (interface-parity 12-DOCS, T-1): the expiring list of a real app on REST, MCP and ``document expiring``."""
from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from fastapi.testclient import TestClient

from archon_search.cli.document import document
from archon_search.sync import path_to_collection_name
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration.conftest import make_real_app, wait_for_job_done
from tests.integration.test_e2a_t2_maintenance_prune_e2e import (
    _trigger_and_poll_maintenance,
)
from tests.integration.test_list_documents_e2e import _at, _doc_id, _expiring, _seed
from tests.integration.test_mcp_roundtrip_t2 import _mcp_call_tool, _mcp_initialize

pytestmark = pytest.mark.integration

_OTHER_KEY = "a" * 64
_MAX_PAGE_LATENCY_S = 5.0
_PERF_DOC_COUNT = 5_001


@dataclass(frozen=True)
class _Caller:
    """One key's view of the app on the three interfaces."""

    client: TestClient
    cli: CliBridge
    key: str
    session: str

    def rest(self, collection: str, **options: Any):
        return self.client.get(
            f"/collections/{collection}/expiring", params=options, headers={"Authorization": f"Bearer {self.key}"}
        )

    def mcp(self, collection: str, **options: Any) -> dict[str, Any]:
        arguments = {"collection": collection, **options}
        return _mcp_call_tool(self.client, self.key, self.session, "list_expiring_documents", arguments)["result"]

    def command(self, collection: str, *flags: str, **options: Any) -> Result:
        args = [part for name, value in options.items() for part in (f"--{name.replace('_', '-')}", str(value))]
        return self.cli.invoke(document, ["expiring", collection, *args, *flags], token=self.key)

    def page(self, collection: str, **options: Any) -> dict[str, Any]:
        """One page, after checking that REST, MCP and ``document expiring --json`` answer it identically."""
        rest = self.rest(collection, **options)
        assert rest.status_code == 200, rest.text
        tool = self.mcp(collection, **options)
        assert not tool.get("isError"), tool
        printed = self.command(collection, "--json", **options)
        assert (printed.exit_code, printed.stderr) == (0, ""), printed.output
        body = rest.json()
        assert tool["structuredContent"] == body
        assert json.loads(printed.stdout) == body
        return body

    def walk(self, collection: str, *, limit: int, **options: Any) -> tuple[list[dict[str, Any]], int, int]:
        """Every item, the common ``total`` and window, following ``next_cursor`` to the end on all three."""
        items: list[dict[str, Any]] = []
        totals: set[int] = set()
        windows: set[int] = set()
        while True:
            page = self.page(collection, limit=limit, **options)
            items += page["items"]
            totals.add(page["total"])
            windows.add(page["within_hours"])
            if page["next_cursor"] is None:
                break
            assert len(page["items"]) == limit
            assert len(items) < page["total"], "the walk does not end"
            options = {"cursor": page["next_cursor"]}
        (total,), (window,) = totals, windows
        return items, total, window

    def not_found(self, collection: str) -> None:
        rest = self.rest(collection)
        assert (rest.status_code, rest.json()) == (404, {"detail": f"Collection {collection!r} not found"})
        tool = self.mcp(collection)
        assert tool["structuredContent"] == {"error": f"Collection {collection!r} not found", "code": "not_found"}
        printed = self.command(collection)
        assert (printed.exit_code, printed.stdout, printed.stderr) == (1, "", f"Collection '{collection}' not found.\n")


@contextmanager
def _callers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, *keys: str
) -> Iterator[list[_Caller]]:
    sessions = [_mcp_initialize(client, key) for key in keys]
    with cli_against_app(client, keys[0], monkeypatch) as cli:
        yield [_Caller(client, cli, key, session) for key, session in zip(keys, sessions)]


def _paths(items: list[dict[str, Any]]) -> list[str]:
    return [item["source_path"] for item in items]


def test_list_expiring_on_all_three(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    older, newer, mixed = _at(days=-3), _at(minutes=-30), _at(days=-1)
    soon, later, far = _at(minutes=30), _at(hours=3), _at(hours=72)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _seed(
            client,
            "all",
            [
                *_expiring("/c/far.md", 1, far),
                *_expiring("/c/later.md", 2, later),
                *_expiring("/c/soon.md", 1, soon),
                *_expiring("/c/undated.md", 2, None),
                *_expiring("/c/mixed.md", 2, mixed),
                *_expiring("/c/mixed.md", 3, later, start=2),
                *_expiring("/c/mixed.md", 1, far, start=5),
                *_expiring("/c/mixed.md", 4, None, start=6),
                *_expiring("/c/newer.md", 1, newer),
                *_expiring("/c/older.md", 1, older),
            ],
        )
        _seed(client, "undated", _expiring("/c/undated.md", 3, None))
        _seed(client, "upcoming", _expiring("/c/later.md", 1, later))
        # Nothing upcoming is inside a 1-hour window: only the overdue file makes the list non-empty.
        _seed(client, "overdue", [*_expiring("/c/past.md", 1, older), *_expiring("/c/far.md", 1, far)])
        with _callers(client, monkeypatch, key) as (caller,):
            default = caller.page("all")
            walked, total, window = caller.walk("all", limit=2)
            narrow, narrow_total, _ = caller.walk("all", limit=1, within_hours=1)
            overdue_only = caller.page("overdue", within_hours=1)
            wide = caller.page("all", within_hours=72 + 1)
            empties = [caller.page(name) for name in ("undated", "upcoming")]
            nothing = caller.page("upcoming", within_hours=1)
            text = caller.command("all", limit=2)
            whole_text = caller.command("all")
            nothing_text = caller.command("upcoming", within_hours=1)

    expected = [
        ("/c/older.md", older, 1, 1, True),
        ("/c/mixed.md", mixed, 5, 10, True),
        ("/c/newer.md", newer, 1, 1, True),
        ("/c/soon.md", soon, 1, 1, False),
        ("/c/later.md", later, 2, 2, False),
    ]
    assert default == {
        "within_hours": 24,
        "items": [
            {
                "doc_id": _doc_id(path),
                "source_path": path,
                "earliest_expires_at": expires,
                "expiring_chunk_count": expiring,
                "chunk_count": chunks,
                "overdue": overdue,
            }
            for path, expires, expiring, chunks, overdue in expected
        ],
        "next_cursor": None,
        "total": 5,
    }
    assert (walked, total, window) == (default["items"], 5, 24)
    assert (_paths(narrow), narrow_total) == (["/c/older.md", "/c/mixed.md", "/c/newer.md", "/c/soon.md"], 4)
    assert (_paths(overdue_only["items"]), overdue_only["total"]) == (["/c/past.md"], 1)
    assert overdue_only["items"][0]["overdue"] is True
    assert _paths(wide["items"]) == [path for path, *_ in expected] + ["/c/far.md"]
    assert wide["items"][1]["expiring_chunk_count"] == 6
    assert empties[0] == {"within_hours": 24, "items": [], "next_cursor": None, "total": 0}
    assert _paths(empties[1]["items"]) == ["/c/later.md"]
    assert nothing == {"within_hours": 1, "items": [], "next_cursor": None, "total": 0}

    assert text.exit_code == 0, text.output
    lines = text.stdout.splitlines()
    assert lines[0].split() == ["ID", "EXPIRES", "(UTC)", "EXPIRING", "STATUS", "PATH"]
    assert lines[1] == "-" * len(lines[0])
    for line, (path, expires, expiring, chunks, _overdue) in zip(lines[2:4], expected):
        assert line.startswith(f"{_doc_id(path)}  {expires[:19].replace('T', ' ')}  {expiring} of {chunks}")
        assert line.endswith(f"overdue  {path}")
    assert lines[4] == "Showing 2 of 5 files overdue or expiring within 24h."
    assert lines[5].startswith("Next page: --cursor ")
    assert len(lines) == 6
    assert whole_text.exit_code == 0, whole_text.output
    rows = [line for line in whole_text.stdout.splitlines() if line.endswith(".md")]
    assert [row.split()[-1] for row in rows] == [path for path, *_ in expected]
    assert ["overdue" in row for row in rows] == [True, True, True, False, False]
    assert "Next page:" not in whole_text.stdout
    soon_date = soon[:19].replace("T", " ")
    assert rows[3] == f"{_doc_id('/c/soon.md')}  {soon_date}  {'1 of 1':<14}  {'':<7}  /c/soon.md"
    assert (nothing_text.exit_code, nothing_text.stdout) == (0, "No files are overdue or expiring within 1h.\n")


def test_list_expiring_real_ingest_ttl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = (tmp_path / "corpus").resolve()
    corpus.mkdir()
    files = {name: corpus / f"{name}.md" for name in ("none", "rest", "mcp", "default")}
    for name, path in files.items():
        path.write_text(f"# {name}\n\nA short note about retrieval, kept for {name}.\n", encoding="utf-8")
    collection = path_to_collection_name(str(corpus))
    spans: dict[str, tuple[datetime, datetime]] = {}
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, config, key):
        # A collection default TTL can be set on a configured folder only. Added after the startup sync, so that sync
        # does not ingest the files.
        config.collections = [str(corpus)]
        headers = {"Authorization": f"Bearer {key}"}
        with _callers(client, monkeypatch, key) as (caller,):

            def ingest_over_rest(name: str, **extra: Any) -> None:
                before = datetime.now(UTC)
                response = client.post(
                    "/ingest", json={"collection": collection, "path": str(files[name]), **extra}, headers=headers
                )
                assert response.status_code == 202, response.text
                wait_for_job_done(client, response.json()["job_id"], what=f"ingest of {name}")
                spans[name] = before, datetime.now(UTC)

            ingest_over_rest("none")
            ingest_over_rest("rest", chunk_ttl_seconds=3600)
            before = datetime.now(UTC)
            arguments = {"path": str(files["mcp"]), "collection": collection, "chunk_ttl_seconds": 1800}
            answer = _mcp_call_tool(client, key, caller.session, "ingest_file", arguments)["result"]
            assert not answer.get("isError") and answer["structuredContent"]["status"] == "ok", answer
            spans["mcp"] = before, datetime.now(UTC)
            patched = client.patch(f"/collections/{collection}", json={"default_ttl_seconds": 7200}, headers=headers)
            assert patched.status_code == 200, patched.text
            ingest_over_rest("default")
            items, total, _ = caller.walk(collection, limit=1)

    assert total == 3
    assert _paths(items) == [str(files[name]) for name in ("mcp", "rest", "default")]
    for item, (name, ttl) in zip(items, (("mcp", 1800), ("rest", 3600), ("default", 7200))):
        before, after = spans[name]
        expires = datetime.fromisoformat(item["earliest_expires_at"])
        assert before + timedelta(seconds=ttl) <= expires <= after + timedelta(seconds=ttl), name
        assert item["overdue"] is False
        assert item["expiring_chunk_count"] == item["chunk_count"] >= 1


def test_list_expiring_visibility_and_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    never_synced = tmp_path / "corpora" / "later"
    never_synced.mkdir(parents=True)
    past, near, due = _at(hours=-1), _at(minutes=20), _at(hours=2)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={_OTHER_KEY: "team"}) as (
        client,
        config,
        key,
    ):
        for collection, namespace, other in (("mine", "default", "team"), ("theirs", "team", "default")):
            _seed(
                client,
                collection,
                [
                    *_expiring("/c/open.md", 1, due),
                    # Hidden chunks of a partly visible file, overdue and under a smaller path: neither may show.
                    *_expiring("/c/part.md", 2, due, acl=[namespace]),
                    *(
                        dataclasses.replace(chunk, source_path="/a/part.md")
                        for chunk in _expiring("/c/part.md", 3, past, acl=[other], start=2)
                    ),
                    *_expiring("/c/hidden.md", 4, past, acl=[other]),
                    # Only its hidden chunk is in the window.
                    *_expiring("/c/outside.md", 1, None),
                    *_expiring("/c/outside.md", 1, near, acl=[other], start=1),
                ],
                namespace=namespace,
            )
        # Configured only after the startup sync, so the folder has no metadata row and no table.
        config.collections = [str(never_synced.resolve())]
        with _callers(client, monkeypatch, key, _OTHER_KEY) as (admin, team):
            restricted = {
                "admin": admin.walk("mine", limit=1),
                "team": team.walk("theirs", limit=1),
            }
            empty = admin.page("later")
            for caller, names in (
                (admin, ("nowhere", "theirs", "__bad", "a" * 300)),
                (team, ("nowhere", "mine", "later", "__bad", "a" * 300)),
            ):
                for name in names:
                    caller.not_found(name)

    for who, (items, total, _window) in restricted.items():
        assert total == 2, who
        assert [
            (item["source_path"], item["expiring_chunk_count"], item["chunk_count"], item["overdue"],
             item["earliest_expires_at"])
            for item in sorted(items, key=lambda item: item["source_path"])
        ] == [("/c/open.md", 1, 1, False, due), ("/c/part.md", 2, 2, False, due)], who
    assert empty == {"within_hours": 24, "items": [], "next_cursor": None, "total": 0}


def test_list_expiring_after_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The seeded paths do not exist on disk: orphan cleanup would remove every seeded chunk.
    toml = "[maintenance]\norphan_cleanup = false\n"
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, maintenance_enabled=True, toml_content=toml
    ) as (client, _config, key):
        _seed(
            client,
            "pruned",
            [
                *(chunk for days in (3, 2, 1) for chunk in _expiring(f"/c/overdue-{days}.md", 2, _at(days=-days))),
                *_expiring("/c/soon.md", 1, _at(hours=1)),
                *_expiring("/c/later.md", 1, _at(hours=2)),
            ],
        )
        with _callers(client, monkeypatch, key) as (caller,):
            # The marker stands on soon.md, which survives the cleanup: a restart from page 1 would repeat it.
            first = caller.page("pruned", limit=4)
            _trigger_and_poll_maintenance(client, key)
            second = caller.page("pruned", limit=4, cursor=first["next_cursor"])

    assert (_paths(first["items"]), first["total"]) == (
        ["/c/overdue-3.md", "/c/overdue-2.md", "/c/overdue-1.md", "/c/soon.md"],
        5,
    )
    assert (_paths(second["items"]), second["total"]) == (["/c/later.md"], 2)
    assert second["next_cursor"] is None


@pytest.mark.benchmark
@pytest.mark.xdist_group("benchmark")
def test_list_expiring_5001_documents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S38: every one of 5,001 documents is inside the window; each page answers in under 5 seconds."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _seed(
            client,
            "perf",
            [
                chunk
                for n in range(_PERF_DOC_COUNT)
                for chunk in _expiring(f"/fake/perf_{n:05d}.txt", 1, _at(minutes=10 + n % 600))
            ],
        )
        cursor: str | None = None
        for page_number in range(1, 4):
            options = {"limit": 200} if cursor is None else {"limit": 200, "cursor": cursor}
            started = time.perf_counter()
            response = client.get(
                "/collections/perf/expiring", params=options, headers={"Authorization": f"Bearer {key}"}
            )
            elapsed = time.perf_counter() - started

            assert response.status_code == 200, response.text
            assert elapsed < _MAX_PAGE_LATENCY_S, f"page {page_number} took {elapsed:.2f} s"
            body = response.json()
            assert (len(body["items"]), body["total"]) == (200, _PERF_DOC_COUNT)
            cursor = body["next_cursor"]
            assert cursor is not None
