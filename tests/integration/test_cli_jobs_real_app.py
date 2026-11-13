"""FE-3 (interface-parity 05-JOBS, C7, S1, S7, S27): ``archon-search jobs show`` against the real app.

The real app is reached through ``cli_against_app`` (``tests/_cli_testclient_bridge.py``), so ``--json`` prints what
``GET /jobs/{id}`` answers, with no port bound.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from archon_search.cli.main import main
from archon_search.types import ExportJob, JobStatus
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration

_NAMESPACE_A = "ns-a"
_NAMESPACE_B = "ns-b"


def _seed_done_export(client, namespace: str, tmp_path: Path, created_at: str | None = None) -> str:
    """Create the export directly DONE: the scheduler never claims a terminal job, so the body cannot change."""
    now = created_at or datetime.now(UTC).isoformat()
    job = ExportJob(
        job_id=str(uuid.uuid4()),
        status=JobStatus.DONE,
        created_at=now,
        updated_at=now,
        namespace=namespace,
        collection="docs",
        output_path=str(tmp_path / "out.tar"),
        tmp_path=str(tmp_path / "out.tmp"),
    )
    return client.app.state.job_store.create_job(job).job_id


def test_cli_jobs_show_json_equals_get_jobs_id_for_the_same_job_and_a_foreign_namespace_job_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_a, key_b = secrets.token_hex(32), secrets.token_hex(32)
    namespaces = {key_a: _NAMESPACE_A, key_b: _NAMESPACE_B}
    with make_real_app(tmp_path, monkeypatch, namespaces=namespaces) as (client, _config, _default_key):
        job_id = _seed_done_export(client, _NAMESPACE_A, tmp_path)
        rest = client.get(f"/jobs/{job_id}", headers={"Authorization": f"Bearer {key_a}"})
        assert rest.status_code == 200, rest.text
        with cli_against_app(client, key_a, monkeypatch) as cli:
            own = cli.invoke(main, ["jobs", "show", job_id, "--json"])
            foreign = cli.invoke(main, ["jobs", "show", job_id, "--json"], token=key_b)
            unknown = cli.invoke(main, ["jobs", "show", "no-such-job", "--json"])

    assert own.exit_code == 0, own.output
    assert own.stderr == ""
    assert json.loads(own.stdout) == rest.json()
    assert own.stdout == json.dumps(rest.json(), indent=2, sort_keys=True) + "\n"
    assert foreign.exit_code == 1
    assert foreign.stdout == ""
    assert foreign.stderr == f"Job {job_id} not found.\n"
    assert unknown.exit_code == 1
    assert unknown.stderr == "Job no-such-job not found.\n"


def _refuse_sleep(_seconds: float) -> None:
    raise AssertionError("a terminal job must not be polled twice")


def test_cli_jobs_show_wait_json_on_a_seeded_done_job_returns_without_sleeping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        # Armed after startup (the app's own wait loops sleep); a second poll of a terminal job would hit it.
        monkeypatch.setattr("archon_search.cli._helpers.time", SimpleNamespace(sleep=_refuse_sleep))
        job_id = _seed_done_export(client, "default", tmp_path)
        expected = client.get(f"/jobs/{job_id}", headers={"Authorization": f"Bearer {api_key}"}).json()
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["jobs", "show", job_id, "--wait", "--json"])

    assert run.exit_code == 0, run.output
    assert run.stderr == ""
    assert json.loads(run.stdout) == expected


def _seed_five_exports(client, tmp_path: Path) -> list[str]:
    """Five DONE exports of ``ns-a`` created one minute apart (recent: the store evicts old jobs), oldest first."""
    start = datetime.now(UTC) - timedelta(minutes=10)
    return [
        _seed_done_export(client, _NAMESPACE_A, tmp_path, (start + timedelta(minutes=minute)).isoformat())
        for minute in range(5)
    ]


def test_cli_jobs_list_json_equals_get_jobs_for_filtered_paged_empty_and_cross_namespace_requests_and_an_id_from_the_list_is_accepted_by_show(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_a, key_b = secrets.token_hex(32), secrets.token_hex(32)
    namespaces = {key_a: _NAMESPACE_A, key_b: _NAMESPACE_B}
    with make_real_app(tmp_path, monkeypatch, namespaces=namespaces) as (client, _config, _default_key):
        oldest_first = _seed_five_exports(client, tmp_path)
        auth_a = {"Authorization": f"Bearer {key_a}"}
        auth_b = {"Authorization": f"Bearer {key_b}"}
        requests = [
            ([], [("limit", "50")], auth_a),
            (["--kind", "export", "--status", "DONE"], [("limit", "50"), ("kind", "export"), ("status", "DONE")], auth_a),
            (["--limit", "2"], [("limit", "2")], auth_a),
            (["--kind", "import"], [("limit", "50"), ("kind", "import")], auth_a),
            (["--source", "user", "--source", "backup"], [("limit", "50"), ("source", "user"), ("source", "backup")], auth_a),
            ([], [("limit", "50")], auth_b),
        ]
        cursor = client.get("/jobs", params=[("limit", "2")], headers=auth_a).json()["next_cursor"]
        assert cursor == oldest_first[3]
        requests.append((["--limit", "2", "--cursor", cursor], [("limit", "2"), ("cursor", cursor)], auth_a))
        requests.append((["--limit", "2", "--cursor", oldest_first[0]], [("limit", "2"), ("cursor", oldest_first[0])], auth_a))

        with cli_against_app(client, key_a, monkeypatch) as cli:
            for flags, query, auth in requests:
                rest = client.get("/jobs", params=query, headers=auth)
                assert rest.status_code == 200, rest.text
                token = auth["Authorization"].removeprefix("Bearer ")
                run = cli.invoke(main, ["jobs", "list", *flags, "--json"], token=token)
                assert run.exit_code == 0, run.output
                assert run.stderr == ""
                assert json.loads(run.stdout) == rest.json()
                assert run.stdout == json.dumps(rest.json(), indent=2, sort_keys=True) + "\n"

            text = cli.invoke(main, ["jobs", "list", "--limit", "2"])
            assert text.exit_code == 0, text.output
            rows = [line for line in text.stdout.splitlines() if line[:36] in oldest_first]
            assert [row[:36] for row in rows] == [oldest_first[4], oldest_first[3]]
            assert "Showing 2 of 5 jobs." in text.stdout
            assert f"Next page: --cursor {oldest_first[3]}" in text.stdout
            shown = cli.invoke(main, ["jobs", "show", rows[0][:36], "--json"])
            assert shown.exit_code == 0, shown.output
            assert json.loads(shown.stdout)["job_id"] == oldest_first[4]

            last = cli.invoke(main, ["jobs", "list", "--cursor", oldest_first[0]])
            assert last.exit_code == 0, last.output
            assert last.stdout.splitlines()[-1] == "Showing 0 of 5 jobs."
            assert "No jobs found." not in last.stdout

            none = cli.invoke(main, ["jobs", "list", "--kind", "import"])
            assert none.stdout == "No jobs found.\n"


def test_cli_jobs_list_prints_the_servers_message_for_a_rejected_filter_a_rejected_cursor_and_a_stale_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        oldest_first = _seed_five_exports(client, tmp_path)
        auth = {"Authorization": f"Bearer {api_key}"}
        cases = [
            [("kind", "nope")],
            [("cursor", "no-such-job")],
            [("cursor", oldest_first[0]), ("kind", "import")],  # the job exists, the filtered list no longer has it
        ]
        flags = [["--kind", "nope"], ["--cursor", "no-such-job"], ["--cursor", oldest_first[0], "--kind", "import"]]
        with cli_against_app(client, api_key, monkeypatch) as cli:
            for query, args in zip(cases, flags, strict=True):
                rest = client.get("/jobs", params=query, headers=auth)
                assert rest.status_code == 422, rest.text
                run = cli.invoke(main, ["jobs", "list", *args])
                assert run.exit_code == 1
                assert run.stdout == ""
                assert run.stderr == f"Error: {rest.json()['detail']}\n"
