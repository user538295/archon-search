"""FE-3 (interface-parity 05-JOBS, C7, S1, S7, S27): ``archon-search jobs show`` against the real app.

The real app is reached through ``cli_against_app`` (``tests/_cli_testclient_bridge.py``), so ``--json`` prints what
``GET /jobs/{id}`` answers, with no port bound.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import UTC, datetime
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


def _seed_done_export(client, namespace: str, tmp_path: Path) -> str:
    """Create the export directly DONE: the scheduler never claims a terminal job, so the body cannot change."""
    now = datetime.now(UTC).isoformat()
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
