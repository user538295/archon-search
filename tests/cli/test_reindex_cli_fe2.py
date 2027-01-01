"""Unit tests for ``archon-search collection reindex`` CLI proxy (FE-2).

Tests:
- test_reindex_submits_job_prints_id: mocked 202 → job_id printed, no polling, exit 0
- test_reindex_wait_polls_to_done: --wait mocked poll sequence → completion marker, exit 0
- test_reindex_server_not_running: ConnectError → "archon-search serve is not running. Start it first.", exit 1
- test_reindexCli_refusalsPrintServerText: 404/409/422/503 → the server's text on stderr, exit 1
- test_reindexCli_nameEncoded_slashOrEmptySendsNothing: the name is one URL path segment
- test_reindexCli_json_matrix_exitCodes: --json with and without --wait; only success exits 0
- test_reindex_wait_exits_1_on_failed: --wait + FAILED → exit 1, no completion marker
- test_reindex_wait_keyboard_interrupt_no_false_complete: Ctrl-C → "Polling stopped", no false completion
- test_reindex_generic_http_error_exits_1: non-ConnectError HTTPError → "Error contacting server", exit 1
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from _cli_server_stub import server_reported_stopped
from click.testing import CliRunner

from archon_search.cli.collection import collection


def _mock_response(status_code: int, body: dict | None = None, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = {}
    resp.json.return_value = body or {}
    resp.text = text or str(body or "")
    return resp


def _job_response(status: str, progress: dict | None = None) -> MagicMock:
    body: dict = {"job_id": "job-abc-123", "status": status}
    if progress:
        body["progress"] = progress
    return _mock_response(200, body)


# ---------------------------------------------------------------------------
# test_reindex_submits_job_prints_id
# ---------------------------------------------------------------------------


def test_reindex_submits_job_prints_id() -> None:
    """202 response → job_id printed to stdout, exit 0; no polling without --wait."""
    runner = CliRunner()
    post_resp = _mock_response(202, {"job_id": "job-reindex-001", "status": "RUNNING"})

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp) as mock_post,
        patch("archon_search.cli._helpers.httpx.get") as mock_get,
    ):
        result = runner.invoke(
            collection,
            ["reindex", "mycol", "--api-url", "http://localhost:8765", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    assert "job-reindex-001" in result.output
    assert "Reindex complete" not in result.output
    mock_post.assert_called_once()
    call_url = mock_post.call_args[0][0]
    assert "/collections/mycol/reindex" in call_url
    _, call_kwargs = mock_post.call_args
    assert call_kwargs.get("headers", {}).get("Authorization") == "Bearer test-key"
    mock_get.assert_not_called()


# ---------------------------------------------------------------------------
# test_reindex_wait_polls_to_done
# ---------------------------------------------------------------------------


def test_reindex_wait_polls_to_done() -> None:
    """--wait causes polling until DONE; completion marker printed, exit 0."""
    runner = CliRunner()
    post_resp = _mock_response(202, {"job_id": "job-reindex-002", "status": "RUNNING"})

    get_job_sequence = [
        _job_response("RUNNING", progress={"phase": "ingest", "processed": 5, "total": 10}),
        _job_response("DONE"),
    ]

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["reindex", "mycol", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    # Job id is printed before polling
    assert "job-reindex-002" in result.output
    # Completion marker is printed after polling finishes
    assert "Reindex complete" in result.output
    # Progress printed during poll
    assert "5/10" in result.output


# ---------------------------------------------------------------------------
# test_reindex_wait_completion_message_exact (S22 regression)
# ---------------------------------------------------------------------------


def test_reindex_wait_completion_message_exact() -> None:
    """S22 regression: --wait on a reindexable collection prints the EXACT
    completion message with the collection name and exits 0.

    Pins the backlog bug ``202607280906-S22-completion_message_present``: the
    reindex command previously errored with "collection not found" (404 from a
    meta-only single-file-ingest collection), so no completion message was ever
    printed. With the route fix (202 → DONE), the CLI must emit the exact
    ``Reindex complete for '<name>'.`` line — asserted verbatim rather than as a
    substring so a truncated or reworded message fails the guard.
    """
    runner = CliRunner()
    post_resp = _mock_response(202, {"job_id": "job-s22-done", "status": "RUNNING"})
    get_job_sequence = [_job_response("DONE")]

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["reindex", "archon_test_docs", "--wait", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    assert "Reindex complete for 'archon_test_docs'." in result.output


# ---------------------------------------------------------------------------
# test_reindex_server_not_running
# ---------------------------------------------------------------------------


def test_reindex_server_not_running() -> None:
    """ConnectError → 'archon-search serve is not running. Start it first.', exit 1."""
    runner = CliRunner()

    with server_reported_stopped(), patch(
        "archon_search.cli.collection.httpx.post",
        side_effect=httpx.ConnectError("Connection refused"),
    ):
        result = runner.invoke(
            collection,
            ["reindex", "mycol", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    assert "not running" in result.output.lower()
    assert "start it first" in result.output.lower()


# ---------------------------------------------------------------------------
# test_reindexCli_refusalsPrintServerText
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status_code", "body", "headers", "line"),
    [
        (404, {"detail": "Collection 'mycol' not found"}, {}, "Error: Collection 'mycol' not found"),
        (409, {"detail": "reindex already in progress"}, {}, "Error: reindex already in progress"),
        (422, {"detail": "nothing to reindex"}, {}, "Error: nothing to reindex"),
        (
            503,
            {"detail": "the collection is busy", "code": "store_busy"},
            {"Retry-After": "5"},
            "Error: the collection is busy (retry after 5s)",
        ),
    ],
)
def test_reindexCli_refusalsPrintServerText(status_code: int, body: dict, headers: dict, line: str) -> None:
    """A refusal prints the server's own text on stderr, nothing on stdout, and exits 1."""
    refusal = _mock_response(status_code, body)
    refusal.headers = headers

    with patch("archon_search.cli.collection.httpx.post", return_value=refusal):
        result = CliRunner().invoke(collection, ["reindex", "mycol", "--wait", "--api-key", "test-key"])

    assert (result.exit_code, result.stdout, result.stderr) == (1, "", f"{line}\n")


# ---------------------------------------------------------------------------
# test_reindexCli_nameEncoded_slashOrEmptySendsNothing
# ---------------------------------------------------------------------------


def test_reindexCli_nameEncoded_slashOrEmptySendsNothing() -> None:
    """The name is one URL path segment; one that cannot be is refused before any request."""
    accepted = _mock_response(202, {"job_id": "job-reindex-enc", "status": "RUNNING"})

    with patch("archon_search.cli.collection.httpx.post", return_value=accepted) as mock_post:
        result = CliRunner().invoke(collection, ["reindex", "..a#b?", "--api-key", "test-key"])
        assert result.exit_code == 0, result.output
        assert mock_post.call_args[0][0] == "http://localhost:8765/collections/%2E%2Ea%23b%3F/reindex"
        mock_post.reset_mock()

        for name, line in (
            ("a/b", "Error: collection 'a/b' not found."),
            ("", "Error: the collection name cannot be empty."),
        ):
            result = CliRunner().invoke(collection, ["reindex", name, "--api-key", "test-key"])
            assert (result.exit_code, result.stderr) == (1, f"{line}\n"), name
        mock_post.assert_not_called()


# ---------------------------------------------------------------------------
# test_reindexCli_json_matrix_exitCodes
# ---------------------------------------------------------------------------

_TICKET = {"job_id": "job-abc-123", "status": "RUNNING"}


def _invoke_json(*flags: str, post: MagicMock, polls: list | None = None):
    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post),
        patch("archon_search.cli._helpers.httpx.get", side_effect=polls or []),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        return CliRunner().invoke(collection, ["reindex", "mycol", "--json", *flags, "--api-key", "test-key"])


def test_reindexCli_json_matrix_exitCodes() -> None:
    """stdout holds only the ticket or the finished job; only success exits 0."""
    submitted = _invoke_json(post=_mock_response(202, _TICKET))
    assert (submitted.exit_code, json.loads(submitted.stdout), submitted.stderr) == (0, _TICKET, "")

    done = _job_response("DONE")
    running = _job_response("RUNNING", progress={"phase": "ingest", "processed": 5, "total": 10})
    waited = _invoke_json("--wait", post=_mock_response(202, _TICKET), polls=[running, done])
    assert (waited.exit_code, json.loads(waited.stdout), waited.stderr) == (0, done.json(), "ingest: 5/10\n")

    for status in ("FAILED", "CANCELLED"):
        job = _mock_response(200, {"job_id": "job-abc-123", "status": status, "error": "internal error"})
        ended = _invoke_json("--wait", post=_mock_response(202, _TICKET), polls=[job])
        assert (ended.exit_code, json.loads(ended.stdout)) == (1, job.json()), status
        assert ended.stderr == f"Job {status}: internal error\n"

    refused = _invoke_json("--wait", post=_mock_response(422, {"detail": "nothing to reindex"}))
    assert (refused.exit_code, refused.stdout, refused.stderr) == (1, "", "Error: nothing to reindex\n")

    unpolled = _invoke_json("--wait", post=_mock_response(202, _TICKET), polls=[httpx.ReadTimeout("timed out")])
    assert (unpolled.exit_code, json.loads(unpolled.stdout)) == (1, _TICKET)
    assert unpolled.stderr == "Error polling job: timed out\n"


# ---------------------------------------------------------------------------
# test_reindexCli_countsPerStatusAndUnit_andWithoutResult
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("unit", ["files", "documents"])
@pytest.mark.parametrize("status", ["DONE", "FAILED", "CANCELLED"])
@pytest.mark.parametrize("has_result", [True, False], ids=["result", "noResult"])
def test_reindexCli_countsPerStatusAndUnit_andWithoutResult(unit: str, status: str, has_result: bool) -> None:
    """A finished job prints its counts in its unit; one without ``result`` prints none."""
    # Only a failed job carries a reason; a cancelled one has none.
    body: dict = {"job_id": "job-abc-123", "status": status, "error": "boom" if status == "FAILED" else None}
    if has_result:
        body["result"] = {"unit": unit, "succeeded": 12, "failed": 2}

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=_mock_response(202, _TICKET)),
        patch("archon_search.cli._helpers.httpx.get", side_effect=[_mock_response(200, body)]),
    ):
        result = CliRunner().invoke(collection, ["reindex", "docs", "--wait", "--api-key", "test-key"])

    counts = f"12 {unit} succeeded, 2 failed."
    submitted = "Reindex job submitted: job-abc-123\n"
    if status == "DONE":
        done = f"Reindex complete for 'docs': {counts}" if has_result else "Reindex complete for 'docs'."
        assert (result.exit_code, result.stdout, result.stderr) == (0, f"{submitted}{done}\n", "")
    else:
        note = f"{counts}\n" if has_result else ""
        ended = "Job FAILED: boom" if status == "FAILED" else "Job CANCELLED"
        assert (result.exit_code, result.stdout, result.stderr) == (1, submitted, f"{ended}\n{note}")


# ---------------------------------------------------------------------------
# test_reindex_wait_exits_1_on_failed
# ---------------------------------------------------------------------------


def test_reindex_wait_exits_1_on_failed() -> None:
    """--wait exits 1 when the job reaches FAILED status; completion marker NOT printed."""
    runner = CliRunner()
    post_resp = _mock_response(202, {"job_id": "job-reindex-fail", "status": "RUNNING"})
    get_job_sequence = [
        _job_response("RUNNING"),
        _job_response("FAILED"),
    ]
    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=get_job_sequence),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["reindex", "mycol", "--wait", "--api-key", "test-key"],
        )
    assert result.exit_code == 1
    assert "Reindex complete" not in result.output


# ---------------------------------------------------------------------------
# test_reindex_wait_keyboard_interrupt_no_false_complete
# ---------------------------------------------------------------------------


def test_reindex_wait_keyboard_interrupt_no_false_complete() -> None:
    """Ctrl-C during --wait polling: 'Polling stopped' printed, 'Reindex complete' NOT printed, exit 0."""
    runner = CliRunner()
    post_resp = _mock_response(202, {"job_id": "job-reindex-kbi", "status": "RUNNING"})

    def _raise_kbi(*args, **kwargs):
        raise KeyboardInterrupt

    with (
        patch("archon_search.cli.collection.httpx.post", return_value=post_resp),
        patch("archon_search.cli._helpers.httpx.get", side_effect=_raise_kbi),
        patch("archon_search.cli._helpers.time.sleep"),
    ):
        result = runner.invoke(
            collection,
            ["reindex", "mycol", "--wait", "--api-key", "test-key"],
        )
    assert result.exit_code == 0
    assert "Polling stopped" in result.output
    assert "Reindex complete" not in result.output


# ---------------------------------------------------------------------------
# test_reindex_generic_http_error_exits_1
# ---------------------------------------------------------------------------


def test_reindex_generic_http_error_exits_1() -> None:
    """Non-ConnectError httpx.HTTPError → 'Error contacting server', exit 1."""
    runner = CliRunner()
    with patch(
        "archon_search.cli.collection.httpx.post",
        side_effect=httpx.ReadTimeout("timed out"),
    ):
        result = runner.invoke(
            collection,
            ["reindex", "mycol", "--api-key", "test-key"],
        )
    assert result.exit_code == 1
    assert "Error contacting server" in result.output
