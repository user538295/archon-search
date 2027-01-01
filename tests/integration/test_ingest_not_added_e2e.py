"""Nothing is silently missing: whatever an ingest did not add is shown with its path and reason (S24, S26)."""
from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.main import main
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import (
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_LIMIT_MB = 1
_LIMIT_TOML = f"[ingest]\nmax_file_mb = {_LIMIT_MB}\n"
_ZIP_ENTRY_LIMIT = 1
# Wire texts, literal on purpose. The server reports the oversized file's size rounded up: 2 MB.
_TOO_LARGE_REASON = (
    "File size 2 MB exceeds the configured limit of 1 MB (`[ingest].max_file_mb`). "
    "Raise the limit in `archon-search.toml` or split the file."
)
_ZIP_LIMIT_REASON = (
    "Failed to parse: The document is a zip archive larger than the configured limits when unpacked "
    "(`[ingest].max_zip_entries`, `[ingest].max_zip_uncompressed_mb`)."
)


def _folder_with_oversized_file(tmp_path: Path) -> tuple[Path, Path, list[Path]]:
    """A folder of two loadable files and one over the limit: ``(folder, oversized, loadable)``."""
    folder = tmp_path / "folder"
    folder.mkdir()
    loadable = [folder / "first.md", folder / "second.md"]
    for path in loadable:
        path.write_text(f"# {path.stem}\n\nSome text to index in the {path.stem} file.\n")
    oversized = folder / "big.md"
    oversized.write_text("word " * (_LIMIT_MB * 1024 * 1024 // 4))
    return folder, oversized, loadable


def _stored_paths(client: TestClient, api_key: str, collection: str) -> set[str]:
    response = client.get(f"/collections/{collection}/documents", headers={"Authorization": f"Bearer {api_key}"})
    assert response.status_code == 200, response.text
    return {item["source_path"] for item in response.json()["items"]}


def test_e2e_oversizedFolderFile_listedOnMcpAndJob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder, oversized, loadable = _folder_with_oversized_file(tmp_path)
    expected_stored = {str(path.resolve()) for path in loadable}

    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=_LIMIT_TOML) as (client, _cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        session = mcp_initialize(client, api_key)
        answer = mcp_tool_call(
            client, api_key, session, "ingest_directory", {"collection": "viamcp", "path": str(folder)}
        )

        submitted = client.post("/ingest", json={"collection": "viarest", "path": str(folder)}, headers=headers)
        assert submitted.status_code == 202, submitted.text
        job_id = submitted.json()["job_id"]
        wait_for_job_done(client, job_id, what="folder ingest")
        job = client.get(f"/jobs/{job_id}", headers=headers).json()

        stored_mcp = _stored_paths(client, api_key, "viamcp")
        stored_rest = _stored_paths(client, api_key, "viarest")

    results = {item["source_path"]: item for item in answer}
    assert set(results) == expected_stored | {str(oversized.resolve())}
    assert {results[path]["status"] for path in expected_stored} == {"ok"}
    refused = results[str(oversized.resolve())]
    assert (refused["status"], refused["code"], refused["error"]) == ("error", "file_too_large", _TOO_LARGE_REASON)

    [listed] = job["result"]["file_results"]
    assert (listed["source_path"], listed["status"], listed["code"], listed["error"]) == (
        str(oversized.resolve()), "error", "file_too_large", _TOO_LARGE_REASON
    )

    assert stored_mcp == expected_stored
    assert stored_rest == expected_stored


def test_e2e_cliWaitPartialLoad_exit3ListsAll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder, oversized, loadable = _folder_with_oversized_file(tmp_path)
    unparsable = folder / "bloated.docx"  # more zip entries than the limit allows, so the parser refuses it
    with ZipFile(unparsable, "w") as archive:
        for number in range(_ZIP_ENTRY_LIMIT + 1):
            archive.writestr(f"entry{number}.xml", "<x/>")
    # Not blank by its bytes (no ASCII whitespace), yet no chunk comes out of it.
    textless = folder / "textless.md"
    textless.write_text("\u3000\u00a0\n", encoding="utf-8")
    (folder / "empty.py").write_bytes(b"")  # nothing to add: neither stored nor listed

    toml = f"[ingest]\nmax_file_mb = {_LIMIT_MB}\nmax_zip_entries = {_ZIP_ENTRY_LIMIT}\n"
    with make_real_app(tmp_path, monkeypatch, toml_content=toml) as (client, _cfg, api_key):
        monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", 0.05)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            result = cli.invoke(main, ["ingest", "--path", str(folder), "--collection", "docs", "--wait"])
        stored = _stored_paths(client, api_key, "docs")

    assert result.exit_code == 3, result.output
    assert "Ingest complete" not in result.stdout
    lines = result.stderr.splitlines()
    assert "Not everything was added to 'docs': 3 not added." in lines
    assert {
        f"{oversized.resolve()}: {_TOO_LARGE_REASON}",
        f"{unparsable.resolve()}: {_ZIP_LIMIT_REASON}",
        f"{textless.resolve()}: no text to index",
    } <= set(lines)
    assert stored == {str(path.resolve()) for path in loadable}


def test_e2e_nothingToIndexIntoNewCollection_answersPerItem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "empty.md").write_text("")
    blank = [{"text": " ", "source_path": str(tmp_path / "virt" / "b.md")}]

    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        session = mcp_initialize(client, api_key)
        documents = mcp_tool_call(
            client, api_key, session, "ingest_documents", {"collection": "newdocs", "documents": blank}
        )
        directory = mcp_tool_call(
            client, api_key, session, "ingest_directory", {"collection": "newdir", "path": str(folder)}
        )
        jobs = []
        for body in ({"collection": "restdocs", "documents": blank}, {"collection": "restdir", "path": str(folder)}):
            submitted = client.post("/ingest", json=body, headers=headers)
            assert submitted.status_code == 202, submitted.text
            wait_for_job_done(client, submitted.json()["job_id"], what="ingest of nothing to index")
            jobs.append(client.get(f"/jobs/{submitted.json()['job_id']}", headers=headers).json())

    assert [(r["status"], r["chunks_created"], r["error"]) for r in documents] == [("error", 0, "no text to index")]
    assert [(r["status"], r["chunks_created"], r["error"]) for r in directory] == [("ok", 0, None)]
    assert [job["status"] for job in jobs] == ["DONE", "DONE"]
    [refused] = jobs[0]["result"]["file_results"]
    assert refused["error"] == "no text to index"
