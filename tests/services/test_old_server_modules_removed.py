"""The search-support, job warm-up and job creation modules moved to ``archon_search.services``; no alias stays behind."""
from __future__ import annotations

import importlib

import pytest


@pytest.mark.parametrize("module", ["_search_budget", "_hyde", "_validators", "_job_warmup", "_collection_job"])
def test_old_server_modules_do_not_import(module: str) -> None:
    """A stale import path must fail loudly rather than resolve through a shim."""
    with pytest.raises(ModuleNotFoundError) as exc:
        importlib.import_module(f"archon_search.server.{module}")
    assert exc.value.name == f"archon_search.server.{module}"
