"""FE-3 (interface-parity 05-JOBS, C7, S1, S7, S27) and FE-3 (interface-parity 06-JOB-RESUME, S1, S4, S6, S7, S34, S47):
``archon-search jobs show`` and ``jobs resume`` against the real app.

The real app is reached through ``cli_against_app`` (``tests/_cli_testclient_bridge.py``), so ``--json`` prints what
``GET /jobs/{id}`` and ``POST /jobs/{id}/resume`` answer, with no port bound.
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
from archon_search.jobs.scheduler import JobScheduler
from archon_search.types import ExportJob, ImportJob, JobStatus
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


# ---------------------------------------------------------------------------
# jobs resume (interface-parity 06-JOB-RESUME, FE-3)
# ---------------------------------------------------------------------------


@pytest.fixture
def paused_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neuter the scheduler tick (before the app starts) so a resumed ``QUEUED`` job stays ``QUEUED``."""
    monkeypatch.setattr(JobScheduler, "_tick", lambda self: None)


def _seed_failed_import(
    client, namespace: str, tmp_path: Path, *, archive: bool = True, created_at: str | None = None
) -> str:
    """Create an import directly ``FAILED`` (the scheduler never claims it); *archive* says whether its file exists."""
    now = created_at or datetime.now(UTC).isoformat()
    job_id = str(uuid.uuid4())
    archive_path = tmp_path / f"{job_id}.tar.gz"
    if archive:
        archive_path.write_bytes(b"archive")
    job = ImportJob(
        job_id=job_id,
        status=JobStatus.FAILED,
        created_at=now,
        updated_at=now,
        namespace=namespace,
        collection="docs",
        archive_path=str(archive_path),
        error="boom",
    )
    return client.app.state.job_store.create_job(job).job_id


def _stored_status(client, job_id: str) -> JobStatus:
    return client.app.state.job_store.get(job_id).status


def test_cli_jobs_resume_json_equals_the_rest_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paused_scheduler: None
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        created_at = datetime.now(UTC).isoformat()
        via_rest = _seed_failed_import(client, "default", tmp_path, created_at=created_at)
        via_cli = _seed_failed_import(client, "default", tmp_path, created_at=created_at)
        rest = client.post(f"/jobs/{via_rest}/resume", headers={"Authorization": f"Bearer {api_key}"})
        assert rest.status_code == 202, rest.text
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["jobs", "resume", via_cli, "--json"])
        stored = _stored_status(client, via_cli)

    assert run.exit_code == 0, run.output
    assert run.stderr == ""
    body = json.loads(run.stdout)
    assert run.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"
    assert body["status"] == "QUEUED"
    assert stored is JobStatus.QUEUED
    assert body["job_id"] == via_cli
    assert rest.json()["job_id"] == via_rest
    # Same job (apart from its id and the write time), same body: field for field, the same keys.
    assert body.keys() == rest.json().keys()
    # (the archive path is named after the job id, the other two differ by design)
    other_keys = body.keys() - {"job_id", "updated_at", "archive_path"}
    assert {key: body[key] for key in other_keys} == {key: rest.json()[key] for key in other_keys}
    assert body["error"] == "boom"


def test_cli_jobs_resume_foreign_and_unknown_id_print_job_not_found_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paused_scheduler: None
) -> None:
    key_a, key_b = secrets.token_hex(32), secrets.token_hex(32)
    namespaces = {key_a: _NAMESPACE_A, key_b: _NAMESPACE_B}
    with make_real_app(tmp_path, monkeypatch, namespaces=namespaces) as (client, _config, _default_key):
        job_id = _seed_failed_import(client, _NAMESPACE_A, tmp_path)
        rest = client.post(f"/jobs/{job_id}/resume", headers={"Authorization": f"Bearer {key_b}"})
        assert rest.status_code == 404, rest.text
        assert rest.json() == {"detail": "Job not found"}
        with cli_against_app(client, key_b, monkeypatch) as cli:
            foreign = cli.invoke(main, ["jobs", "resume", job_id])
            foreign_json = cli.invoke(main, ["jobs", "resume", job_id, "--json"])
            unknown = cli.invoke(main, ["jobs", "resume", "no-such-job"])
        stored = _stored_status(client, job_id)

    for run, name in ((foreign, job_id), (foreign_json, job_id), (unknown, "no-such-job")):
        assert run.exit_code == 1
        assert run.stdout == ""
        assert run.stderr == f"Job {name} not found.\n"
    assert stored is JobStatus.FAILED


def test_cli_jobs_resume_not_failed_and_source_missing_print_the_server_text_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paused_scheduler: None
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        auth = {"Authorization": f"Bearer {api_key}"}
        done = _seed_done_export(client, "default", tmp_path)
        gone = _seed_failed_import(client, "default", tmp_path, archive=False)
        cases = []
        for job_id, status, expected_status in ((done, 409, JobStatus.DONE), (gone, 422, JobStatus.FAILED)):
            rest = client.post(f"/jobs/{job_id}/resume", headers=auth)
            assert rest.status_code == status, rest.text
            cases.append((job_id, rest.json()["detail"], expected_status))
        with cli_against_app(client, api_key, monkeypatch) as cli:
            runs = [cli.invoke(main, ["jobs", "resume", job_id]) for job_id, _detail, _status in cases]
        stored = [_stored_status(client, job_id) for job_id, _detail, _status in cases]

    assert "DONE" in cases[0][1]
    assert cases[1][1] == "source archive not found; cannot resume"
    for run, (_job_id, detail, _status) in zip(runs, cases, strict=True):
        assert run.exit_code == 1
        assert run.stdout == ""
        assert run.stderr == f"Error: {detail}\n"
    assert stored == [status for _job_id, _detail, status in cases]


def _script_the_poll_sleeps(monkeypatch: pytest.MonkeyPatch, client, job_id: str, *updates: dict) -> list[float]:
    """Make each ``--wait`` poll sleep apply the next of *updates* to the stored job (no real sleep); returns the sleeps.

    The paused scheduler never runs the resumed job, so the test plays the server's part between two polls.
    """
    pending = list(updates)
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if pending:
            client.app.state.job_store.update(job_id, **pending.pop(0))

    monkeypatch.setattr("archon_search.cli._helpers.time", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", 1)
    return sleeps


def test_cli_jobs_resume_wait_prints_the_final_job_and_exits_with_the_status_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paused_scheduler: None
) -> None:
    ends = [
        (JobStatus.DONE, 0),
        (JobStatus.FAILED, 1),
        (JobStatus.FAILED_EXPIRED, 1),
        (JobStatus.CANCELLED, 1),
    ]
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        auth = {"Authorization": f"Bearer {api_key}"}
        runs = []
        with cli_against_app(client, api_key, monkeypatch) as cli:
            for status, _code in ends:
                job_id = _seed_failed_import(client, "default", tmp_path)
                _script_the_poll_sleeps(monkeypatch, client, job_id, {"status": status})
                runs.append((job_id, cli.invoke(main, ["jobs", "resume", job_id, "--wait"])))

            # --json: progress lines go to stderr, stdout holds only the final body.
            json_id = _seed_failed_import(client, "default", tmp_path)
            progress = {"processed": 1, "total": 2, "phase": "importing"}
            _script_the_poll_sleeps(
                monkeypatch, client, json_id, {"status": JobStatus.RUNNING, "progress": progress}, {"status": JobStatus.DONE}
            )
            json_run = cli.invoke(main, ["jobs", "resume", json_id, "--wait", "--json"])
            json_final = client.get(f"/jobs/{json_id}", headers=auth).json()

            # A job that never ends: the timeout message on stderr, nothing on stdout, exit 0, the job continues.
            slow_id = _seed_failed_import(client, "default", tmp_path)
            sleeps = _script_the_poll_sleeps(monkeypatch, client, slow_id)
            timeout_run = cli.invoke(main, ["jobs", "resume", slow_id, "--wait", "--timeout", "2"])
        slow_status = _stored_status(client, slow_id)

    for (job_id, run), (status, code) in zip(runs, ends, strict=True):
        assert run.exit_code == code, run.output
        assert run.stderr == ""
        assert job_id in run.stdout
        assert status.value in run.stdout
    assert json_run.exit_code == 0, json_run.output
    assert json.loads(json_run.stdout) == json_final
    assert json_final["status"] == "DONE"
    assert "importing: 1/2" in json_run.stderr
    assert "importing: 1/2" not in json_run.stdout
    assert timeout_run.exit_code == 0, timeout_run.output
    assert timeout_run.stdout == ""
    assert timeout_run.stderr == f"Timed out after 2s. Job {slow_id} continues on server.\n"
    assert len(sleeps) == 2
    assert slow_status is JobStatus.QUEUED
