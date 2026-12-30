"""``JobsService`` over a real file-backed ``JobStore``: a reload evicts old jobs, and a 200-job namespace pages by 50."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from archon_search.jobs.store import _EVICTION_DAYS, JobStore
from archon_search.services.authz import AuthIdentity
from archon_search.services.jobs_command import (
    JobsListCommand,
)
from archon_search.services.jobs_service import CURSOR_STALE_DETAIL, JobsService
from archon_search.services.list_limits import LIST_DEFAULT_LIMIT, LIST_MAX_LIMIT
from archon_search.services.service_error import ServiceError

pytestmark = pytest.mark.integration

CALLER = AuthIdentity(namespace="default", admin=False)


def _row(job_id: str, created: datetime, *, updated: datetime | None = None, status: str = "DONE") -> dict[str, object]:
    return {
        "job_id": job_id,
        "status": status,
        "created_at": created.isoformat(),
        "updated_at": (updated or created).isoformat(),
        "namespace": CALLER.namespace,
    }


def _write(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text(json.dumps(rows))


def test_stale_cursor_after_a_store_reload_is_rejected_and_survivors_list_the_same(tmp_path: Path) -> None:
    path = tmp_path / "jobs.json"
    now = datetime.now(UTC)
    old = now - timedelta(days=_EVICTION_DAYS + 1)
    _write(path, [_row("fresh-1", now), _row("fresh-2", now - timedelta(minutes=1)), _row("evicted", now - timedelta(minutes=2))])
    cursor = JobsService(JobStore(path)).list(JobsListCommand(limit=3), CALLER).items[-1].job_id
    assert cursor == "evicted"  # a valid last-item cursor before the restart
    _write(path, [_row("fresh-1", now), _row("fresh-2", now - timedelta(minutes=1)), _row("evicted", now - timedelta(minutes=2), updated=old)])

    reloaded = JobsService(JobStore(path))
    survivors = reloaded.list(JobsListCommand(), CALLER)
    assert [j.job_id for j in survivors.items] == ["fresh-1", "fresh-2"]
    assert survivors.total == 2
    with pytest.raises(ServiceError) as caught:
        reloaded.list(JobsListCommand(cursor=cursor), CALLER)
    assert caught.value.detail == CURSOR_STALE_DETAIL
    assert [j.job_id for j in JobsService(JobStore(path)).list(JobsListCommand(), CALLER).items] == ["fresh-1", "fresh-2"]


def test_more_than_200_jobs_default_page_is_50_and_limit_200_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "jobs.json"
    now = datetime.now(UTC)
    _write(path, [_row(f"job-{i:03d}", now - timedelta(seconds=i)) for i in range(250)])
    service = JobsService(JobStore(path))

    default = service.list(JobsListCommand(), CALLER)
    assert len(default.items) == LIST_DEFAULT_LIMIT == 50
    assert default.total == 250
    assert default.next_cursor == "job-049"

    biggest = service.list(JobsListCommand(limit=LIST_MAX_LIMIT), CALLER)
    assert len(biggest.items) == 200
    assert biggest.total == 250
    assert biggest.next_cursor == "job-199"

    rest = service.list(JobsListCommand(limit=LIST_MAX_LIMIT, cursor=biggest.next_cursor), CALLER)
    assert rest.items[0].job_id == "job-200"
    assert len(rest.items) == 50
    assert rest.next_cursor is None
