"""Tests for CLI collection subcommands."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from _cli_server_stub import server_reported_stopped
from click.testing import CliRunner

from archon_search.cli.collection import collection
from archon_search.store import _FIXED_WIDTH_TS_RE

# ---------------------------------------------------------------------------
# 1. Pure regex contract tests (no I/O)
# ---------------------------------------------------------------------------


def test_legacy_format_regex_rejects_known_legacy_shapes() -> None:
    """The strict fixed-width regex must reject non-canonical forms."""
    from datetime import datetime

    from archon_search._types import normalize_iso_utc

    rejects = [
        "2026-05-21T10:00:00Z",         # no microseconds
        "2026-05-21T10:00:00+00:00",    # offset notation
        "2026-05-21T10:00:00.123Z",     # 3-digit microseconds (milliseconds only)
        "2026-05-21T10:00:00",          # no tz at all
    ]
    accepts = [
        "2026-05-21T10:00:00.000000Z",  # canonical fixed-width
    ]
    for s in rejects:
        assert not _FIXED_WIDTH_TS_RE.match(s), f"Expected regex to reject: {s!r}"
    for s in accepts:
        assert _FIXED_WIDTH_TS_RE.match(s), f"Expected regex to accept: {s!r}"

    # normalize_iso_utc always produces output accepted by the regex
    normalized = normalize_iso_utc(datetime.now(UTC))
    assert _FIXED_WIDTH_TS_RE.match(normalized), (
        f"normalize_iso_utc output {normalized!r} not accepted by _FIXED_WIDTH_TS_RE"
    )


# ---------------------------------------------------------------------------
# Helpers shared by unit tests below
# ---------------------------------------------------------------------------


def _mock_response(status_code: int, body: dict | None = None, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body or {}
    resp.text = text or str(body or "")
    return resp


# ---------------------------------------------------------------------------
# 2. Unit tests: proxy forwards options correctly via httpx POST
# ---------------------------------------------------------------------------


def test_reindex_metadata_no_normalize_timestamps_passes_false_to_body() -> None:
    """--no-normalize-timestamps must send normalize_timestamps=False in request body."""
    runner = CliRunner()
    post_resp = _mock_response(202, {"job_id": "job-rm-001", "status": "RUNNING"})

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp) as mock_post:
        result = runner.invoke(
            collection,
            ["reindex-metadata", "my-col", "--no-normalize-timestamps", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    _, call_kwargs = mock_post.call_args
    body = call_kwargs.get("json", {})
    assert body.get("normalize_timestamps") is False


def test_reindex_metadata_normalize_timestamps_dry_run_sends_correct_body() -> None:
    """--dry-run with --normalize-timestamps sends dry_run=true and normalize_timestamps=true."""
    runner = CliRunner()
    post_resp = _mock_response(202, {"job_id": "job-rm-002", "status": "RUNNING"})

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp) as mock_post:
        result = runner.invoke(
            collection,
            ["reindex-metadata", "my-col", "--dry-run", "--normalize-timestamps", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    _, call_kwargs = mock_post.call_args
    body = call_kwargs.get("json", {})
    assert body.get("dry_run") is True
    assert body.get("normalize_timestamps") is True


# ---------------------------------------------------------------------------
# Integration tests (require a real LanceDB store)
# ---------------------------------------------------------------------------

_DIM = 4


def _doc_id() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


def _chunk_record(source_path: str, **overrides):
    from datetime import datetime

    from archon_search._types import ChunkRecord

    did = overrides.pop("doc_id", _doc_id())
    return ChunkRecord(
        doc_id=did,
        chunk_id=overrides.pop("chunk_id", f"{did}-000000"),
        text=overrides.pop("text", "timestamp normalization test"),
        vector=overrides.pop("vector", [0.0] * _DIM),
        source_path=source_path,
        indexed_at=overrides.pop("indexed_at", datetime.now(UTC).isoformat()),
        ingested_by=overrides.pop("ingested_by", "cli"),
        **overrides,
    )


async def _force_legacy_timestamps(store, col: str, chunk_id: str) -> None:
    """Inject legacy (non-fixed-width) timestamp values into a row."""
    db = store._require_connected()
    table = await db.open_table(col)
    await table.update(
        where=f"chunk_id = '{chunk_id}'",
        updates={
            "indexed_at": "2026-05-21T10:00:00Z",
            "updated_at": "2026-05-21T10:00:00+00:00",
        },
    )


async def _read_raw(store, col: str, chunk_id: str) -> dict:
    db = store._require_connected()
    table = await db.open_table(col)
    rows = await table.query().where(f"chunk_id = '{chunk_id}'").to_list()
    assert len(rows) == 1
    return rows[0]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_reindex_metadata_normalize_timestamps_rewrites_legacy_rows(
    connected_store,
    tmp_path: Path,
) -> None:
    """Legacy timestamp formats are rewritten to fixed-width after reindex-metadata."""
    col = f"test-ts-{uuid.uuid4().hex[:8]}"
    await connected_store.ensure_collection(col, _DIM)

    src = tmp_path / "doc.md"
    src.write_text("hello")
    chunk = _chunk_record(str(src))
    await connected_store.ingest_chunks(col, [chunk])
    await _force_legacy_timestamps(connected_store, col, chunk.chunk_id)

    result = await connected_store.reindex_metadata(col, normalize_timestamps=True)
    assert result.ts_normalized >= 1

    row = await _read_raw(connected_store, col, chunk.chunk_id)
    assert _FIXED_WIDTH_TS_RE.match(row["indexed_at"]), f"indexed_at not fixed-width: {row['indexed_at']!r}"
    assert not row["updated_at"] or _FIXED_WIDTH_TS_RE.match(row["updated_at"]), (
        f"updated_at not fixed-width: {row['updated_at']!r}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_reindex_metadata_normalize_timestamps_idempotent(
    connected_store,
    tmp_path: Path,
) -> None:
    """Running reindex-metadata --normalize-timestamps twice is a no-op on second run."""
    col = f"test-ts-idem-{uuid.uuid4().hex[:8]}"
    await connected_store.ensure_collection(col, _DIM)

    src = tmp_path / "doc2.md"
    src.write_text("world")
    chunk = _chunk_record(str(src))
    await connected_store.ingest_chunks(col, [chunk])
    await _force_legacy_timestamps(connected_store, col, chunk.chunk_id)

    # First run — should normalize
    r1 = await connected_store.reindex_metadata(col, normalize_timestamps=True)
    assert r1.ts_normalized >= 1

    # Second run — should find nothing to normalize
    r2 = await connected_store.reindex_metadata(col, normalize_timestamps=True)
    assert r2.ts_normalized == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_reindex_metadata_normalize_timestamps_progress_logged(
    connected_store,
    tmp_path: Path,
) -> None:
    """Progress callback fires during timestamp normalization pass."""
    col = f"test-ts-prog-{uuid.uuid4().hex[:8]}"
    await connected_store.ensure_collection(col, _DIM)

    src = tmp_path / "doc3.md"
    src.write_text("progress check")
    chunk = _chunk_record(str(src))
    await connected_store.ingest_chunks(col, [chunk])
    await _force_legacy_timestamps(connected_store, col, chunk.chunk_id)

    calls: list[tuple[int, int]] = []
    await connected_store.reindex_metadata(
        col,
        normalize_timestamps=True,
        progress_cb=lambda p, t: calls.append((p, t)),
    )
    assert calls, "progress_cb must be invoked at least once"
    assert calls[-1][0] == calls[-1][1]  # processed == total at final call



# ---------------------------------------------------------------------------
# BE-5: collection migrate --dry-run subcommand
# ---------------------------------------------------------------------------


def _pending_response(collection: str, specs: list[dict], schema_version: int = 0) -> dict:
    """Build a MigrationPendingResponse-shaped dict."""
    return {
        "collection": collection,
        "pending": specs,
        "schema_version": schema_version,
    }


def _mock_http_response(status_code: int, body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


def test_migrate_cli_dry_run_prints_pending() -> None:
    """--dry-run fetches GET /collections/{name}/migrations/pending and prints migration names."""
    runner = CliRunner()
    specs = [
        {"name": "migrate_namespace", "kind": "in_place", "description": "Add namespace column", "introduced_at": 0},
        {"name": "migrate_description_embedding", "kind": "in_place", "description": "Add description_embedding", "introduced_at": 0},
    ]
    get_resp = _mock_http_response(200, _pending_response("mycol", specs))

    with patch("archon_search.cli.collection.httpx.get", return_value=get_resp) as mock_get:
        result = runner.invoke(collection, ["migrate", "mycol", "--dry-run", "--api-key", "test-key"])

    assert result.exit_code == 0, result.output
    assert "migrate_namespace" in result.output
    assert "migrate_description_embedding" in result.output
    mock_get.assert_called_once()
    call_url = mock_get.call_args[0][0]
    assert "/collections/mycol/migrations/pending" in call_url
    _, call_kwargs = mock_get.call_args
    assert call_kwargs.get("headers", {}).get("Authorization") == "Bearer test-key"


def test_migrate_cli_no_flags_defaults_to_dry_run() -> None:
    """Running without flags behaves identically to --dry-run (prints pending, no mutation)."""
    runner = CliRunner()
    specs = [
        {"name": "migrate_acl", "kind": "in_place", "description": "Add ACL columns", "introduced_at": 0},
    ]
    get_resp = _mock_http_response(200, _pending_response("mycol", specs))

    with patch("archon_search.cli.collection.httpx.get", return_value=get_resp) as mock_get, patch("archon_search.cli.collection.httpx.post") as mock_post:
        result = runner.invoke(collection, ["migrate", "mycol", "--api-key", "test-key"])

    assert result.exit_code == 0, result.output
    assert "migrate_acl" in result.output
    mock_get.assert_called_once()
    mock_post.assert_not_called()


def test_migrate_cli_empty_pending_prints_up_to_date() -> None:
    """When no migrations are pending, CLI prints an 'up to date' message."""
    runner = CliRunner()
    get_resp = _mock_http_response(200, _pending_response("mycol", []))

    with patch("archon_search.cli.collection.httpx.get", return_value=get_resp):
        result = runner.invoke(collection, ["migrate", "mycol", "--dry-run", "--api-key", "test-key"])

    assert result.exit_code == 0, result.output
    assert "up to date" in result.output.lower() or "no pending" in result.output.lower()


def test_migrate_cli_404_prints_not_found() -> None:
    """404 response prints collection-not-found error and exits with code 1."""
    runner = CliRunner()
    get_resp = _mock_http_response(404, {"detail": "Collection 'mycol' not found"})

    with patch("archon_search.cli.collection.httpx.get", return_value=get_resp):
        result = runner.invoke(collection, ["migrate", "mycol", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert "not found" in result.output.lower()


def test_migrate_cli_connection_error_exits_1() -> None:
    """Connection failure prints error and exits with code 1."""
    runner = CliRunner()

    with server_reported_stopped(), patch("archon_search.cli.collection.httpx.get", side_effect=httpx.ConnectError("Connection refused")):
        result = runner.invoke(collection, ["migrate", "mycol", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert "not running" in result.output.lower()


# ---------------------------------------------------------------------------
# BE-8: collection migrate --apply flag (in-place sync path)
# ---------------------------------------------------------------------------


def test_migrate_cli_apply_in_place_prints_summary() -> None:
    """--apply calls POST /collections/{name}/migrate and prints applied migration names."""
    runner = CliRunner()
    post_resp = _mock_http_response(200, {"migrations_applied": ["migrate_namespace", "migrate_acl"]})

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp) as mock_post:
        result = runner.invoke(collection, ["migrate", "mycol", "--apply", "--api-key", "test-key"])

    assert result.exit_code == 0, result.output
    assert "migrate_namespace" in result.output
    assert "migrate_acl" in result.output
    mock_post.assert_called_once()
    call_url = mock_post.call_args[0][0]
    assert "/collections/mycol/migrate" in call_url
    _, call_kwargs = mock_post.call_args
    assert call_kwargs.get("headers", {}).get("Authorization") == "Bearer test-key"
    assert call_kwargs.get("json") == {"dry_run": False, "backup_confirmed": False}


def test_migrate_cli_apply_and_dry_run_mutually_exclusive() -> None:
    """Passing both --apply and --dry-run raises a usage error and exits non-zero."""
    runner = CliRunner()

    result = runner.invoke(collection, ["migrate", "mycol", "--apply", "--dry-run", "--api-key", "test-key"])

    assert result.exit_code != 0
    assert "mutually exclusive" in result.output.lower()


def test_migrate_cli_apply_empty_migrations_prints_up_to_date() -> None:
    """--apply with no pending migrations prints an 'up to date' message."""
    runner = CliRunner()
    post_resp = _mock_http_response(200, {"migrations_applied": []})

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp):
        result = runner.invoke(collection, ["migrate", "mycol", "--apply", "--api-key", "test-key"])

    assert result.exit_code == 0, result.output
    assert "up to date" in result.output.lower() or "no migrations" in result.output.lower()


def test_migrate_cli_apply_404_prints_not_found() -> None:
    """--apply with 404 response prints collection-not-found error and exits 1."""
    runner = CliRunner()
    post_resp = _mock_http_response(404, {"detail": "Not found"})

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp):
        result = runner.invoke(collection, ["migrate", "mycol", "--apply", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert "not found" in result.output.lower()


def test_migrate_cli_apply_connection_error_exits_1() -> None:
    """--apply with connection failure prints error and exits 1."""
    runner = CliRunner()

    with server_reported_stopped(), patch("archon_search.cli.collection.httpx.post", side_effect=httpx.ConnectError("Connection refused")):
        result = runner.invoke(collection, ["migrate", "mycol", "--apply", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert "not running" in result.output.lower()


# ---------------------------------------------------------------------------
# BE-14: collection migrate --backup-first --wait flags (rewrite async path)
# ---------------------------------------------------------------------------


def _job_response(job_id: str, status: str, phase: str = "", processed: int = 0, total: int = 0) -> dict:
    """Build a minimal GET /jobs/{id} response dict."""
    body: dict = {"job_id": job_id, "status": status}
    if phase or processed or total:
        body["progress"] = {"phase": phase, "processed": processed, "total": total}
    return body


def test_migrate_cli_wait_polls_until_done_exits_0() -> None:
    """--apply --backup-first --wait polls job until DONE and exits 0; progress output printed."""
    runner = CliRunner()
    job_id = "job-abc-123"

    # POST /migrate returns 202 with job_id (rewrite job created)
    post_resp = _mock_http_response(202, {"job_id": job_id, "status": "RUNNING"})

    # GET /jobs/{id} returns QUEUED → RUNNING (with progress) → DONE
    get_job_sequence = [
        _mock_http_response(200, _job_response(job_id, "QUEUED")),
        _mock_http_response(200, _job_response(job_id, "RUNNING", phase="rewrite", processed=100, total=250)),
        _mock_http_response(200, _job_response(job_id, "DONE")),
    ]

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp) as mock_post,
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),  # no real sleeping in tests
    ):
        result = runner.invoke(
            collection,
            ["migrate", "mycol", "--apply", "--backup-first", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    # Progress line should appear: "rewrite: 100/250"
    assert "100/250" in result.output
    assert "rewrite" in result.output.lower()
    # --backup-first must send backup_confirmed: True in POST body
    _, post_kwargs = mock_post.call_args
    assert post_kwargs.get("json", {}).get("backup_confirmed") is True


def test_migrate_cli_wait_exits_1_on_failed() -> None:
    """--wait exits with code 1 when the job reaches FAILED status."""
    runner = CliRunner()
    job_id = "job-fail-999"

    post_resp = _mock_http_response(202, {"job_id": job_id, "status": "RUNNING"})
    get_job_sequence = [
        _mock_http_response(200, _job_response(job_id, "RUNNING", phase="rewrite", processed=50, total=200)),
        _mock_http_response(200, _job_response(job_id, "FAILED")),
    ]

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["migrate", "mycol", "--apply", "--backup-first", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 1


def test_migrate_cli_wait_exits_1_on_cancelled() -> None:
    """--wait exits with code 1 when the job reaches CANCELLED status."""
    runner = CliRunner()
    job_id = "job-cancel-999"

    post_resp = _mock_http_response(202, {"job_id": job_id, "status": "RUNNING"})
    get_job_sequence = [
        _mock_http_response(200, _job_response(job_id, "RUNNING", phase="rewrite", processed=50, total=200)),
        _mock_http_response(200, _job_response(job_id, "CANCELLED")),
    ]

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["migrate", "mycol", "--apply", "--backup-first", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 1


def test_migrate_cli_backup_first_without_wait_prints_job_id() -> None:
    """--apply --backup-first without --wait submits job and prints job_id; no polling occurs."""
    runner = CliRunner()

    post_resp = _mock_http_response(202, {"job_id": "job-xyz", "status": "RUNNING"})

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli.collection.httpx.get") as mock_get,
    ):
        result = runner.invoke(
            collection,
            ["migrate", "mycol", "--apply", "--backup-first", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    assert "job-xyz" in result.output
    mock_get.assert_not_called()


def test_migrate_cli_wait_poll_error_exits_1() -> None:
    """When GET /jobs returns 500 during polling, CLI exits 1 with an error message."""
    runner = CliRunner()

    post_resp = _mock_http_response(202, {"job_id": "job-poll-err", "status": "RUNNING"})
    get_resp_500 = _mock_http_response(500, {"detail": "internal server error"})
    get_resp_500.text = "internal server error"

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", return_value=get_resp_500),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["migrate", "mycol", "--apply", "--backup-first", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    assert "error" in result.output.lower() or "500" in result.output


def test_migrate_cli_backup_first_required_for_rewrite() -> None:
    """When rewrite migration is pending and --backup-first is omitted, server returns 422; CLI exits non-zero."""
    runner = CliRunner()
    # Server rejects because backup_confirmed is False/absent
    post_resp = _mock_http_response(422, {"detail": "backup_confirmed required for rewrite migrations"})

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp):
        result = runner.invoke(
            collection,
            ["migrate", "mycol", "--apply", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code != 0
    # CLI should propagate the error message
    assert "422" in result.output or "backup_confirmed" in result.output.lower() or "error" in result.output.lower()


def test_migrate_cli_wait_without_apply_is_error() -> None:
    """--wait without --apply is a usage error (cannot poll a job that hasn't been created)."""
    runner = CliRunner()

    result = runner.invoke(
        collection,
        ["migrate", "mycol", "--wait", "--api-key", "test-key"],
    )

    assert result.exit_code != 0


def test_migrate_cli_backup_first_without_apply_is_error() -> None:
    """--backup-first without --apply is a usage error; prints a clear error and exits 1."""
    runner = CliRunner()

    result = runner.invoke(
        collection,
        ["migrate", "mycol", "--backup-first", "--api-key", "test-key"],
    )

    assert result.exit_code == 1
    assert "--backup-first requires --apply" in result.output


# ---------------------------------------------------------------------------
# FE-4: collection add — httpx proxy tests
# ---------------------------------------------------------------------------


def _add_job_response(job_id: str, status: str, collection_name: str = "my_docs") -> dict:
    """Build a minimal 202 /collections POST or GET /jobs/{id} response dict."""
    return {"job_id": job_id, "status": status, "collection": collection_name}


def test_add_submits_job_prints_id_and_server_collection_name() -> None:
    """Mocked 202 with 'collection' field → job_id + server-derived collection name printed, exit 0."""
    runner = CliRunner()
    job_id = "job-add-001"
    post_resp = MagicMock()
    post_resp.status_code = 202
    post_resp.json.return_value = _add_job_response(job_id, "QUEUED", "my_docs")

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp) as mock_post:
        result = runner.invoke(
            collection,
            ["add", "/some/path/my docs", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    assert job_id in result.output
    assert "my_docs" in result.output
    assert f"Track progress with: archon-search jobs show {job_id}" in result.output
    assert "jobs status" not in result.output
    mock_post.assert_called_once()
    call_url, call_kwargs = mock_post.call_args[0][0], mock_post.call_args[1]
    assert call_url == "http://localhost:8765/collections/"
    # Must include the path in the request body
    posted_json = call_kwargs.get("json", {})
    assert posted_json.get("path") == "/some/path/my docs"
    # Must send auth header
    assert call_kwargs.get("headers", {}).get("Authorization") == "Bearer test-key"
    # S51: collection add is a CLI-initiated ingest → must attribute chunks as
    # "cli" via the X-Ingested-By header the server honors, not the default "http".
    assert call_kwargs.get("headers", {}).get("X-Ingested-By") == "cli"


def test_add_with_wait_polls_to_done() -> None:
    """Mocked poll → completion, exit 0."""
    runner = CliRunner()
    job_id = "job-add-002"

    post_resp = MagicMock()
    post_resp.status_code = 202
    post_resp.json.return_value = _add_job_response(job_id, "QUEUED", "my_collection")

    get_job_sequence = [
        MagicMock(status_code=200, json=lambda: {"job_id": job_id, "status": "RUNNING"}),
        MagicMock(status_code=200, json=lambda: {"job_id": job_id, "status": "DONE"}),
    ]

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["add", "/some/path", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    assert job_id in result.output
    # Completion message must appear — proves the RUNNING→DONE poll actually ran
    assert "ingested successfully" in result.output.lower()


def test_add_does_not_call_load_config() -> None:
    """add must not import load_config — it is a pure HTTP proxy."""
    import archon_search.cli.collection as col_mod

    assert not hasattr(col_mod, "load_config"), (
        "load_config must not be imported in collection.py — add is a pure HTTP proxy"
    )

    post_resp = MagicMock()
    post_resp.status_code = 202
    post_resp.json.return_value = _add_job_response("job-add-003", "QUEUED", "mypath")

    with patch("archon_search.cli.collection.httpx.post", return_value=post_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["add", "/some/path", "--api-key", "test-key"])

    assert result.exit_code == 0, result.output


def test_add_409_with_a_too_deeply_nested_body_prints_the_body_not_a_traceback() -> None:
    resp = httpx.Response(409, text="[" * 100_000)

    with patch("archon_search.cli.collection.httpx.post", return_value=resp):
        result = CliRunner().invoke(collection, ["add", "/some/path", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.stderr.startswith("Error: [")


def test_list_cmd_a_too_deeply_nested_body_is_an_unexpected_response_not_a_traceback() -> None:
    resp = httpx.Response(200, text="[" * 100_000)

    with patch("archon_search.cli.collection.httpx.get", return_value=resp):
        result = CliRunner().invoke(collection, ["list", "--api-key", "testkey"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Error: server returned unexpected response: the JSON is nested too deeply" in result.stderr


def test_add_server_not_running_exits_1() -> None:
    """ConnectError → human-readable error, exit 1."""
    runner = CliRunner()

    with server_reported_stopped(), patch(
        "archon_search.cli.collection.httpx.post",
        side_effect=httpx.ConnectError("Connection refused"),
    ):
        result = runner.invoke(
            collection,
            ["add", "/some/path", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    assert "not running" in result.output.lower() or "start it first" in result.output.lower()


def test_add_with_wait_exits_1_on_failed() -> None:
    """--wait exits with code 1 when the job reaches FAILED status."""
    runner = CliRunner()
    job_id = "job-add-fail-001"

    post_resp = MagicMock()
    post_resp.status_code = 202
    post_resp.json.return_value = _add_job_response(job_id, "QUEUED", "my_docs")

    get_job_sequence = [
        _mock_http_response(200, _job_response(job_id, "RUNNING")),
        _mock_http_response(200, _job_response(job_id, "FAILED")),
    ]

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["add", "/some/path", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    assert "ingested successfully" not in result.output


def test_add_generic_http_error_exits_1() -> None:
    """Generic HTTPError (e.g. ReadTimeout) → 'Error contacting server' message, exit 1."""
    runner = CliRunner()

    with patch(
        "archon_search.cli.collection.httpx.post",
        side_effect=httpx.ReadTimeout("Read timeout"),
    ):
        result = runner.invoke(
            collection,
            ["add", "/some/path", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    assert "error contacting server" in result.output.lower()


@pytest.mark.parametrize(
    ("args", "sent"),
    [
        (["docs/../my docs/"], {"path": "docs/../my docs/"}),
        (["/data/docs", "--model", "BAAI/bge-small-en-v1.5"], {"path": "/data/docs", "embedding_model": "BAAI/bge-small-en-v1.5"}),
    ],
)
def test_add_modelSentOnlyWhenGiven_pathAsTyped(args: list[str], sent: dict) -> None:
    resp = httpx.Response(202, json=_add_job_response("job-m", "QUEUED"))

    with patch("archon_search.cli.collection.httpx.post", return_value=resp) as post:
        result = CliRunner().invoke(collection, ["add", *args, "--api-key", "test-key"])

    assert result.exit_code == 0, result.output
    assert post.call_args.kwargs["json"] == sent


@pytest.mark.parametrize(
    ("status", "detail", "headers", "line"),
    [
        (400, "unsafe path: denied", {}, "Error: unsafe path: denied"),
        (403, "admin key required", {}, "Error: admin key required"),
        (409, "collection name already registered", {}, "Error: collection name already registered"),
        (422, [{"loc": ["body", "path"], "msg": "Value error, path must be absolute"}], {}, "Error: path must be absolute"),
        (500, "could not add\x1b the\ncollection", {}, "Error: could not add  the collection"),
        (503, "store busy", {"Retry-After": "5"}, "Error: store busy (retry after 5s)"),
    ],
)
def test_add_refusalPrintsServerReason(status: int, detail: object, headers: dict, line: str) -> None:
    resp = httpx.Response(status, json={"detail": detail}, headers=headers)

    with patch("archon_search.cli.collection.httpx.post", return_value=resp):
        result = CliRunner().invoke(collection, ["add", "/some/path", "--api-key", "test-key"])

    assert (result.exit_code, result.stdout, result.stderr) == (1, "", line + "\n")


@pytest.mark.parametrize(
    ("resp", "line"),
    [
        (httpx.Response(502, text="<html>\nBad\x1b gateway</html>"), "Error: <html> Bad  gateway</html>"),
        (
            httpx.Response(401),
            "Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.",
        ),
        (httpx.Response(503, json={"detail": {"code": "ingest_busy", "message": "ingest is busy"}}), "Error: ingest is busy"),
        (httpx.Response(503, json={"detail": "store busy"}, headers={"Retry-After": "soon"}), "Error: store busy"),
    ],
    ids=["proxy-page", "bare-401", "coded-detail", "non-numeric-retry-after"],
)
def test_add_refusalOfUnusualShape(resp: httpx.Response, line: str) -> None:
    with patch("archon_search.cli.collection.httpx.post", return_value=resp):
        result = CliRunner().invoke(collection, ["add", "/some/path", "--api-key", "test-key"])

    assert (result.exit_code, result.stdout, result.stderr) == (1, "", line + "\n")


@pytest.mark.parametrize(
    ("poll", "reason"),
    [
        (httpx.Response(404, text="no such\njob"), "Error polling job: server returned 404: no such job"),
        (httpx.ConnectError("refused"), "not running"),
        (httpx.ReadTimeout("slow"), "Error polling job: slow"),
    ],
    ids=["non-200", "connect", "transport"],
)
def test_add_jsonWait_failedPollStillPrintsTicket(poll: object, reason: str) -> None:
    ticket = _add_job_response("job-p", "QUEUED")

    with (
        server_reported_stopped(),
        patch("archon_search.cli.collection.httpx.post", return_value=httpx.Response(202, json=ticket)),
        patch("archon_search.cli._helpers.httpx.get", side_effect=[poll, httpx.ConnectError("the /ready probe")]),
    ):
        result = CliRunner().invoke(collection, ["add", "/some/path", "--json", "--wait", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert json.loads(result.stdout) == ticket
    assert reason in result.stderr


def test_add_textWait_failedJobLineAndCleanedTicketLines() -> None:
    ticket = _add_job_response("job\x1b1", "QUEUED", "my\ndocs")
    failed = {**ticket, "status": "FAILED", "error": "boom\x1b\nagain"}

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=httpx.Response(202, json=ticket)),
        patch("archon_search.cli._helpers.httpx.get", return_value=httpx.Response(200, json=failed)),
    ):
        result = CliRunner().invoke(collection, ["add", "/some/path", "--wait", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert result.stdout.splitlines() == [
        "Add collection job submitted: job 1. Collection: 'my docs'",
        "Track progress with: archon-search jobs show job 1",
    ]
    assert result.stderr == "Job FAILED: boom  again\n"


@pytest.mark.parametrize("body", [{}, {"job_id": "j"}, []])
def test_add_unexpectedTicket_exitsWithOneLine(body: object) -> None:
    resp = httpx.Response(202, json=body)

    with patch("archon_search.cli.collection.httpx.post", return_value=resp):
        result = CliRunner().invoke(collection, ["add", "/some/path", "--api-key", "test-key"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.stderr.startswith("Error: server returned unexpected response")


@pytest.mark.parametrize(
    ("final", "args", "exit_code"),
    [
        (None, ["--json"], 0),
        ("DONE", ["--json", "--wait"], 0),
        ("FAILED", ["--json", "--wait"], 1),
        ("CANCELLED", ["--json", "--wait"], 1),
        ("INTERRUPTED", ["--json", "--wait"], 0),
    ],
)
def test_add_jsonAndWait(final: str | None, args: list[str], exit_code: int) -> None:
    ticket = _add_job_response("job-j", "QUEUED")
    finished = {**ticket, "status": final, "error": "boom\nagain"}
    running = {**ticket, "status": "RUNNING", "progress": {"phase": "embed", "processed": 1, "total": 2}}
    last = KeyboardInterrupt() if final == "INTERRUPTED" else httpx.Response(200, json=finished)

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=httpx.Response(202, json=ticket)),
        patch("archon_search.cli._helpers.httpx.get", side_effect=[httpx.Response(200, json=running), last]) as get,
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = CliRunner().invoke(collection, ["add", "/some/path", *args, "--api-key", "test-key"])

    assert result.exit_code == exit_code, result.output
    expected = finished if final in ("DONE", "FAILED", "CANCELLED") else ticket
    assert json.loads(result.stdout) == expected
    if final is None:
        get.assert_not_called()
        assert result.stderr == ""
    else:
        assert "embed: 1/2" in result.stderr
    if exit_code:
        assert f"Job {final}: boom again" in result.stderr


def test_create_pipeline_not_a_module_attribute() -> None:
    """C2: create_pipeline must not be a module-level attribute after the import move."""
    import archon_search.cli.collection as col_mod

    assert not hasattr(col_mod, "create_pipeline"), (
        "create_pipeline must not be a module attribute — it must live inside the command bodies"
    )


def test_list_cmd_displays_collections() -> None:
    """list_cmd proxies GET /collections/ and prints name/docs/chunks."""
    collections_data = [
        {"name": "mytest-list", "doc_count": 0, "chunk_count": 0, "namespace": "default", "status": "not_yet_indexed", "path": "/data/mytest-list", "active_embedding_model": "", "needs_reindex": False, "searchable": True, "pending_embedding_model": None, "last_indexed": None, "last_described": None},
    ]
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = collections_data

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["list", "--api-key", "testkey"])

    assert result.exit_code == 0, result.output
    assert "mytest-list  docs=0  chunks=0" in result.output


def test_info_displays_formatted_output() -> None:
    """info prints labeled key-value lines from GET /collections/{name} (replaces S3/S10)."""
    detail = {
        "name": "mytest-info",
        "description": None,
        "namespace": "default",
        "doc_count": 0,
        "chunk_count": 0,
        "active_embedding_model": "BAAI/bge-small-en-v1.5",
        "pending_embedding_model": None,
        "needs_reindex": False,
        "reindex_job_id": None,
        "last_indexed": None,
        "default_ttl_seconds": None,
        "schema_version": 0,
        "centroid_present": False,
        "path": "/data/mytest-info",
        "status": "ready",
        "acl_protected_count": 0,
        "acl_open_count": 0,
    }
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = detail

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "mytest-info", "--api-key", "testkey"])

    assert result.exit_code == 0, result.output
    assert "mytest-info" in result.output
    assert "doc_count: 0" in result.output
    assert "chunk_count: 0" in result.output


def test_list_cmd_empty_returns_no_collections_message() -> None:
    """list_cmd prints the empty message when server returns an empty list."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = []

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["list", "--api-key", "testkey"])

    assert result.exit_code == 0, result.output
    assert "No collections found." in result.output


# ---------------------------------------------------------------------------
# S284: list output hints where to look when a collection has no docs
# ---------------------------------------------------------------------------


def test_list_cmd_empty_collection_hints_jobs_and_log_path() -> None:
    """S284: a collection with doc_count == 0 triggers a hint mentioning
    `jobs list` and the server log path so users know where to find the reason."""
    collections_data = [
        {"name": "failed-col", "doc_count": 0, "chunk_count": 0, "namespace": "default", "status": "not_yet_indexed", "path": "/data/failed-col", "active_embedding_model": "", "needs_reindex": False, "searchable": True, "pending_embedding_model": None, "last_indexed": None, "last_described": None},
    ]
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = collections_data

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["list", "--api-key", "testkey"])

    assert result.exit_code == 0, result.output
    assert "jobs list" in result.output
    assert "archon-search jobs show <id>" in result.output
    assert "jobs status" not in result.output
    assert "archon-search.log" in result.output


def test_list_cmd_all_collections_have_docs_no_hint() -> None:
    """S284: the hint is conditional — it must NOT appear when every collection
    has docs > 0."""
    collections_data = [
        {"name": "good-col", "doc_count": 3, "chunk_count": 12, "namespace": "default", "status": "done", "path": "/data/good-col", "active_embedding_model": "", "needs_reindex": False, "searchable": True, "pending_embedding_model": None, "last_indexed": None, "last_described": None},
    ]
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = collections_data

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["list", "--api-key", "testkey"])

    assert result.exit_code == 0, result.output
    assert "jobs list" not in result.output
    assert "archon-search.log" not in result.output


def test_info_not_found_exits_1_via_http() -> None:
    """info exits 1 with 'not found' when server returns 404 (HTTP proxy path)."""
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.text = '{"detail": "Collection not found"}'

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "nonexistent-col", "--api-key", "k"])

    assert result.exit_code == 1, result.output
    assert "nonexistent-col" in result.output
    assert "not found" in result.output.lower()


# ---------------------------------------------------------------------------
# collection info — HTTP proxy (brief 350)
# ---------------------------------------------------------------------------


def test_info_proxies_get_to_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """info calls GET /collections/{name} and prints formatted key-value lines (brief 350)."""
    detail = {
        "name": "mycol",
        "description": "A test collection",
        "namespace": "default",
        "doc_count": 7,
        "chunk_count": 42,
        "active_embedding_model": "BAAI/bge-small-en-v1.5",
        "pending_embedding_model": None,
        "needs_reindex": False,
        "reindex_job_id": None,
        "last_indexed": "2026-01-15T10:00:00.000000Z",
        "default_ttl_seconds": None,
        "schema_version": 1,
        "centroid_present": True,
        "path": "/data/mycol",
        "status": "ready",
        "acl_protected_count": 0,
        "acl_open_count": 0,
    }
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = detail

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp) as mock_get:
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "mycol", "--api-key", "testkey"])

    assert result.exit_code == 0, result.output
    assert "mycol" in result.output
    assert "doc_count: 7" in result.output
    assert "chunk_count: 42" in result.output
    assert "centroid_present: True" in result.output
    assert "schema_version: 1" in result.output
    assert "last_indexed: 2026-01-15T10:00:00.000000Z" in result.output
    # null optional fields are omitted (pending_embedding_model, reindex_job_id, description)
    assert "pending_embedding_model" not in result.output
    # default_ttl_seconds=None is shown (not an omitted field per brief 350)
    assert "default_ttl_seconds: None" in result.output
    assert "description: A test collection" in result.output

    # Confirm the GET call went to the right URL
    called_url = mock_get.call_args[0][0]
    assert called_url.endswith("/collections/mycol")

    # Confirm Authorization header sent
    _, call_kwargs = mock_get.call_args
    assert call_kwargs["headers"]["Authorization"] == "Bearer testkey"


def test_info_server_not_running_exits_1() -> None:
    """info exits 1 with a 'not running' message when server is unreachable (brief 350)."""
    with server_reported_stopped(), patch("archon_search.cli.collection.httpx.get", side_effect=httpx.ConnectError("refused")):
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "mycol"])

    assert result.exit_code == 1
    assert "not running" in result.output.lower()


def test_info_http_error_exits_1() -> None:
    """info exits 1 with 'Error contacting server' on non-ConnectError network errors (brief 350)."""
    import httpx as _httpx
    with patch("archon_search.cli.collection.httpx.get", side_effect=_httpx.ReadTimeout("timeout")):
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "mycol"])

    assert result.exit_code == 1
    assert "error contacting server" in result.output.lower()


def test_info_non_200_exits_1() -> None:
    """info exits 1 with the server's words for unexpected status codes (brief 350)."""
    mock_resp = httpx.Response(500, text="Internal Server Error")

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "mycol", "--api-key", "testkey"])

    assert result.exit_code == 1
    assert "Error: Internal Server Error" in result.output


def test_info_404_exits_1() -> None:
    """info exits 1 with 'not found' when server returns 404 (brief 350)."""
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.text = '{"detail": "Collection not found"}'

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "missing-col"])

    assert result.exit_code == 1
    assert "missing-col" in result.output
    assert "not found" in result.output.lower()


def test_info_last_indexed_null_shows_never() -> None:
    """last_indexed=null is displayed as 'never' (brief 350)."""
    detail = {
        "name": "mycol",
        "description": "",
        "namespace": "default",
        "doc_count": 0,
        "chunk_count": 0,
        "active_embedding_model": "BAAI/bge-small-en-v1.5",
        "pending_embedding_model": None,
        "needs_reindex": False,
        "reindex_job_id": None,
        "last_indexed": None,
        "default_ttl_seconds": 7200,
        "schema_version": 0,
        "centroid_present": False,
        "path": "/data/mycol",
        "status": "ready",
        "acl_protected_count": 0,
        "acl_open_count": 0,
    }
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = detail

    with patch("archon_search.cli.collection.httpx.get", return_value=mock_resp):
        runner = CliRunner()
        result = runner.invoke(collection, ["info", "mycol", "--api-key", "testkey"])

    assert result.exit_code == 0, result.output
    assert "last_indexed: never" in result.output
    assert "default_ttl_seconds: 7200" in result.output
    # empty string is omitted
    assert "description" not in result.output


# ---------------------------------------------------------------------------
# HTTP timeout of the calls to routes that may wait for a collection lock
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command_path", "patched_call", "args"),
    [
        pytest.param("archon_search.cli.collection.collection", "collection.httpx.post", ["add", "/data/docs"], id="add"),
        pytest.param("archon_search.cli.collection.collection", "collection.httpx.delete", ["remove", "docs"], id="remove"),
        pytest.param(
            "archon_search.cli.collection.collection", "collection.httpx.patch", ["update", "docs", "--model", "m"],
            id="update",
        ),
        pytest.param("archon_search.cli.collection.collection", "collection.httpx.post", ["reindex", "docs"], id="reindex"),
        pytest.param(
            "archon_search.cli.collection.collection", "collection.httpx.post", ["reindex-metadata", "docs"],
            id="reindex-metadata",
        ),
        pytest.param(
            "archon_search.cli.collection.collection", "collection.httpx.post", ["migrate", "docs", "--apply"],
            id="migrate-apply",
        ),
        pytest.param("archon_search.cli.ingest.ingest", "ingest.httpx.post", ["--path", "/data/docs"], id="ingest"),
        pytest.param(
            "archon_search.cli.graph_cmd.graph_cmd", "graph_cmd.httpx.post", ["build-communities", "docs"],
            id="graph-build-communities",
        ),
    ],
)
def test_cli_call_to_a_lock_waiting_route_outlasts_the_servers_lock_wait(
    command_path: str, patched_call: str, args: list[str]
) -> None:
    """These routes may wait up to INGEST_LOCK_TIMEOUT_S for the collection lock before they answer: the CLI waits
    longer than that, instead of httpx's 5 s default reporting "Error contacting server" while the server goes on to
    act on the request."""
    import importlib

    from archon_search.cli._helpers import _LOCK_WAITING_REQUEST_TIMEOUT_S
    from archon_search.constants import INGEST_LOCK_TIMEOUT_S

    module_path, command_name = command_path.rsplit(".", 1)
    command = getattr(importlib.import_module(module_path), command_name)

    with patch(f"archon_search.cli.{patched_call}", return_value=_mock_response(500, text="boom")) as call:
        CliRunner().invoke(command, [*args, "--api-key", "test-key"])

    call.assert_called_once()
    assert call.call_args.kwargs["timeout"] == _LOCK_WAITING_REQUEST_TIMEOUT_S
    assert _LOCK_WAITING_REQUEST_TIMEOUT_S > INGEST_LOCK_TIMEOUT_S
