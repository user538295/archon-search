"""A folder job lists every file that was not added, with its path and reason (S16, S24, S25, S47)."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.parser import ParseError
from archon_search.store import StoreBusyError
from tests.integration.conftest import make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

_MB = 1024 * 1024


def _doc_id(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode()).hexdigest()


def _ingest_folder(client: TestClient, api_key: str, folder: Path) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    response = client.post("/ingest", json={"collection": "docs", "path": str(folder)}, headers=headers)
    assert response.status_code == 202, response.text
    return wait_for_job_done(client, response.json()["job_id"], what="folder ingest").result


def test_folderJob_oversizedUnparsableBusy_listedWithReason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    good, big, broken, busy = (folder / name for name in ("good.md", "big.md", "broken.md", "busy.md"))
    good.write_text("# Good\n\nSome text to index.\n")
    big.write_text("word " * (_MB // 4))
    broken.write_text("# Broken\n\nThe parser refuses this file.\n")
    busy.write_text("# Busy\n\nThis write meets a busy collection.\n")

    with make_real_app(tmp_path, monkeypatch, toml_content="[ingest]\nmax_file_mb = 1\n") as (client, _cfg, api_key):
        store = client.app.state.search_store
        write = store.ingest_chunks

        async def ingest_chunks(collection: str, records: list[Any], **kwargs: Any) -> Any:
            if records[0].doc_id == _doc_id(busy):
                raise StoreBusyError(timeout_s=1.0)
            return await write(collection, records, **kwargs)

        monkeypatch.setattr(store, "ingest_chunks", ingest_chunks)
        parser = client.app.state.pipeline._parser
        parse = parser.parse

        async def parse_or_fail(path: Path) -> str:
            if path.name == broken.name:
                raise ParseError(path, ValueError("unreadable"))
            return await parse(path)

        monkeypatch.setattr(parser, "parse", parse_or_fail)
        result = _ingest_folder(client, api_key, folder)

    listed = {entry["source_path"]: entry for entry in result["file_results"]}
    assert set(listed) == {str(p.resolve()) for p in (big, broken, busy)}
    for path, code, reason in (
        (big, "file_too_large", "[ingest].max_file_mb"),
        (broken, "parse_error", "Failed to parse: "),
        (busy, None, "the collection was busy with another write; retry later"),
    ):
        entry = listed[str(path.resolve())]
        assert (entry["doc_id"], entry["status"], entry["code"]) == (_doc_id(path), "error", code)
        assert reason in entry["error"]
        assert str(folder) not in entry["error"]


def test_folderJob_blankFileNotListed_textlessListed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "good.md").write_text("# Good\n\nSome text to index.\n")
    (folder / "empty.py").write_bytes(b"")
    (folder / "blank.md").write_text(" \n\t\n")
    # Not blank by its bytes (no ASCII whitespace), yet no chunk comes out of it.
    textless = folder / "textless.md"
    textless.write_text("\u3000\u00a0\n", encoding="utf-8")

    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        result = _ingest_folder(client, api_key, folder)

    assert result["file_results"] == [
        {
            "doc_id": _doc_id(textless),
            "source_path": str(textless.resolve()),
            "status": "error",
            "code": None,
            "error": "no text to index",
        }
    ]
