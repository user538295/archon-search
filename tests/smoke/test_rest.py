"""Smoke tests for REST and MCP endpoints (subprocess-server-level), plus meta-tests
about the smoke suite as a whole.

Most tests here issue real HTTP requests (via ``httpx``; one drives ``/mcp/`` with a real ``fastmcp`` client) against the
session-scoped ``smoke_server`` fixture's live ``archon-search serve``
subprocess, and assert responses are correctly shaped and human-readable
(no raw ``CollectionMeta(`` repr, etc.). Two tests instead invoke ``pytest``
itself as a subprocess to assert properties of the smoke suite's collection
and execution (``test_smoke_excluded_from_default_run``,
``test_full_smoke_suite_passes``) — grouped here alongside the REST tests
rather than in a new file, since the plan's architecture names only
``conftest.py``/``test_cli.py``/``test_rest.py`` as smoke-suite files.

Module-level ``pytestmark`` serialises this file on one xdist worker so that
all smoke tests share the single session-scoped server subprocess (matches
the pattern in ``tests/smoke/test_cli.py``).
"""

from __future__ import annotations

import gc
import os
import re
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

pytestmark = pytest.mark.xdist_group("smoke_e2e")

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Walking-skeleton REST test (S8) — requires the smoke_server fixture
# ---------------------------------------------------------------------------


def test_health_no_auth_returns_200(smoke_server) -> None:
    """``GET /health`` is auth-exempt (``middleware_auth.py`` ``_EXEMPT_PATHS``)
    and must return 200 with ``{"status": "running"}`` even with no
    ``Authorization`` header.
    """
    response = httpx.get(f"{smoke_server.base_url}/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "running"
    assert "CollectionMeta(" not in response.text


# ---------------------------------------------------------------------------
# Authenticated REST endpoint assertions (S9-S13) — require the smoke_server
# fixture and its pre-seeded ``smoke`` collection
# ---------------------------------------------------------------------------


def test_ready_returns_200(smoke_server) -> None:
    """``GET /ready`` is auth-exempt and must return 200 with ``ready: true``
    once the fixture's health/ready poll has already succeeded (S9).
    """
    response = httpx.get(f"{smoke_server.base_url}/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    # A pending models check gates readiness (S631) — ready:true must never carry it.
    assert body["checks"]["models"] != "pending", body


def test_status_returns_json_no_reprs(smoke_server) -> None:
    """``GET /status`` with a valid Bearer token must return 200, parse as
    JSON, and contain no raw Python reprs or embedding vector arrays (S10,
    S16 partial).
    """
    headers = {"Authorization": f"Bearer {smoke_server.api_key}"}
    response = httpx.get(f"{smoke_server.base_url}/status", headers=headers)

    assert response.status_code == 200
    response.json()
    assert "CollectionMeta(" not in response.text
    assert "[0." not in response.text


def test_collections_list_has_at_least_one_entry(smoke_server) -> None:
    """``GET /collections/`` with a valid Bearer token must return 200 and a
    JSON array with at least the pre-seeded ``smoke`` collection (S11).
    """
    headers = {"Authorization": f"Bearer {smoke_server.api_key}"}
    response = httpx.get(f"{smoke_server.base_url}/collections/", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, list)
    assert len(body) >= 1


def test_collection_detail_doc_count_positive(smoke_server) -> None:
    """``GET /collections/smoke`` with a valid Bearer token must return 200,
    a JSON body with no Python reprs, and ``doc_count > 0`` (S12).
    """
    headers = {"Authorization": f"Bearer {smoke_server.api_key}"}
    response = httpx.get(f"{smoke_server.base_url}/collections/smoke", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["doc_count"] > 0
    assert "CollectionMeta(" not in response.text


@pytest.mark.skipif(
    os.environ.get("SMOKE_NO_TIMING") == "1", reason="timing disabled"
)
def test_search_returns_results_within_5s(smoke_server) -> None:
    """``POST /search`` against the pre-seeded ``smoke`` collection must
    return 200 within 5 seconds, with ``results`` as a JSON array and no raw
    Python reprs or embedding vector arrays in the output (S13, S16).
    """
    headers = {"Authorization": f"Bearer {smoke_server.api_key}"}

    t0 = time.monotonic()
    response = httpx.post(
        f"{smoke_server.base_url}/search",
        json={"query": "test", "collection": "smoke"},
        headers=headers,
    )
    elapsed = time.monotonic() - t0

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["results"], list)
    assert "[0." not in response.text
    assert "CollectionMeta(" not in response.text
    assert elapsed < 5.0


_MCP_CALL_TIMEOUT_S: float = 30.0


async def test_smoke_mcp_search_returns_results(smoke_server) -> None:
    """A real ``fastmcp`` client on ``/mcp/`` of the live server calls ``search`` on the
    pre-seeded ``smoke`` collection with the smoke API key and gets non-empty results (S30).
    The client is closed by its ``async with``; ``gc.collect()`` makes a leaked transport
    surface here (``error::ResourceWarning``), not in a later test.
    """
    headers = {"Authorization": f"Bearer {smoke_server.api_key}"}
    transport = StreamableHttpTransport(f"{smoke_server.base_url}/mcp/", headers=headers)
    async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
        result = await mcp.call_tool("search", {"query": "cross-encoder reranker", "collection": "smoke"})
    gc.collect()

    payload = result.structured_content
    assert payload is not None, result
    # A tool-level failure comes back as a normal ``{error, code}`` dict, not as an MCP error result.
    assert "code" not in payload, payload
    assert payload["results"], payload
    assert any("reranker" in hit["text"].lower() for hit in payload["results"]), payload
    assert "[0." not in str(payload)
    assert "CollectionMeta(" not in str(payload)


# ---------------------------------------------------------------------------
# Default-run exclusion check (S17) — no smoke_server dependency
# ---------------------------------------------------------------------------


def test_smoke_excluded_from_default_run() -> None:
    """The default ``uv run pytest`` (no path argument) must not collect
    ``tests/smoke/`` — collecting it would spawn the smoke server subprocess
    on every default run.

    Runs pytest in ``--collect-only`` mode as a subprocess, with
    ``PYTEST_ADDOPTS`` cleared so the outer test runner's own addopts (e.g. an
    IDE integration) cannot mask the assertion, and asserts the path token
    ``"tests/smoke/"`` is absent from the collected output (not the bare word
    ``"smoke"``, which would false-positive on ``tests/test_docker_smoke.py``).

    Uses ``-o addopts=`` (not ``-p no:xdist``) to override the ini's
    ``addopts``: the ini bakes in ``-n 8 --dist=loadgroup`` (xdist flags), and
    disabling the xdist plugin outright makes pytest reject those flags as
    unrecognized before collection even starts — that would make this
    assertion pass vacuously on a usage-error message rather than real
    collection output. Note ``-o addopts=`` also strips the ini's own
    ``-m "not live_benchmark and not smoke"`` filter for this subprocess call,
    so this test exercises only the ``norecursedirs``-based half of the
    documented dual guard (the mechanism that actually prevents the default
    run from collecting ``tests/smoke/``); it does not separately verify the
    ``-m`` marker filter, which ``test_smoke_marker_in_pyproject`` (in
    ``test_cli.py``) already asserts statically.
    """
    result = subprocess.run(
        [
            "uv",
            "run",
            "pytest",
            "--collect-only",
            "-q",
            "--no-header",
            "--no-cov",
            "-o",
            "addopts=",
        ],
        env={**os.environ, "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
        timeout=120,
        cwd=REPO_ROOT,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, (
        f"collection subprocess failed (returncode={result.returncode}): {output}"
    )
    assert "tests/test_docker_smoke.py" in output, (
        "positive control failed: a known non-smoke test path token is "
        "missing from the output, so collection did not genuinely run"
    )
    assert "tests/smoke/" not in output


# ---------------------------------------------------------------------------
# g15 T-1 — /explain always returns acl_gate on ExplainResult; ExplainNearMiss
# items do not carry it. HTTP-level assertion against the live smoke server.
# ---------------------------------------------------------------------------


def test_e2e_explain_acl_gate_always_present(smoke_server) -> None:
    """``POST /explain`` must include ``acl_gate`` on every ``ExplainResult``
    with no flag required (S6) — ``ExplainRequest`` has no ``acl_context`` field
    by design (C2); ``acl_gate`` is unconditional on ``/explain``.
    ``near_misses[]`` items must not carry an ``acl_gate`` key.

    Uses the pre-seeded ``smoke`` collection. Because those docs have no ACL
    rule configured, every result's ``acl_gate.source`` is ``"collection_default"``.
    ``top_k=1`` is intentional: it forces the remaining indexed chunks into
    ``near_misses`` so the no-``acl_gate`` assertion is non-vacuous.

    Assertions (in order):
    - ``POST /explain`` returns 200.
    - ``results`` is a non-empty list (positive control: pre-condition for the
      per-result loop — an empty list would make the loop vacuously pass).
    - Every item in ``results[]`` carries the key ``"acl_gate"``.
    - Every ``acl_gate`` object has all four fields: ``allowed_principals``,
      ``source``, ``sidecar_path``, ``warnings``.
    - ``acl_gate.source == "collection_default"`` for plain docs with no ACL rule.
    - ``acl_gate.allowed_principals`` is ``None`` for the collection_default case.
    - ``acl_gate.sidecar_path`` is ``None`` for the collection_default case.
    - ``acl_gate.warnings`` is ``[]`` for plain docs with no ACL issues.
    - ``near_misses`` is non-empty (pre-condition: smoke corpus must have > 1 chunk).
    - No item in ``near_misses[]`` carries an ``"acl_gate"`` key.
    """
    headers = {"Authorization": f"Bearer {smoke_server.api_key}"}

    response = httpx.post(
        f"{smoke_server.base_url}/explain",
        json={"query": "vector search retrieval", "collection": "smoke", "top_k": 1},
        headers=headers,
        timeout=30,
    )

    assert response.status_code == 200, (
        f"POST /explain failed: {response.status_code} {response.text}"
    )
    body = response.json()

    results = body.get("results", [])
    assert results, (
        "POST /explain returned an empty 'results' list — cannot assert per-result "
        "acl_gate presence on an empty set (fixture pre-condition failure)"
    )

    for i, result in enumerate(results):
        assert "acl_gate" in result, (
            f"results[{i}] is missing 'acl_gate' (S6 — /explain must always include it): "
            f"{result.keys()!r}"
        )
        gate = result["acl_gate"]
        for field in ("allowed_principals", "source", "sidecar_path", "warnings"):
            assert field in gate, (
                f"results[{i}].acl_gate is missing field '{field}': {gate!r}"
            )
        assert gate["source"] == "collection_default", (
            f"results[{i}].acl_gate.source must be 'collection_default' for plain "
            f"docs with no ACL rule (S3); got: {gate['source']!r}"
        )
        assert gate["allowed_principals"] is None, (
            f"results[{i}].acl_gate.allowed_principals must be null for plain docs; "
            f"got: {gate['allowed_principals']!r}"
        )
        assert gate["sidecar_path"] is None, (
            f"results[{i}].acl_gate.sidecar_path must be null for collection_default "
            f"case; got: {gate['sidecar_path']!r}"
        )
        assert gate["warnings"] == [], (
            f"results[{i}].acl_gate.warnings must be [] for plain docs with no ACL "
            f"issues; got: {gate['warnings']!r}"
        )

    near_misses = body.get("near_misses", [])
    assert near_misses, (
        "POST /explain with top_k=1 must produce near_misses from the remaining "
        "indexed chunks (pre-condition: smoke corpus must have > 1 chunk); "
        "acl_gate absence on near_misses cannot be proven against an empty set"
    )
    for i, miss in enumerate(near_misses):
        assert "acl_gate" not in miss, (
            f"near_misses[{i}] must NOT carry 'acl_gate' (near-misses are ranking "
            f"rejects, not ACL results — C2, Q6): keys={miss.keys()!r}"
        )


# ---------------------------------------------------------------------------
# Full-suite e2e meta-test (T-1) — no smoke_server dependency (spawns its own)
# ---------------------------------------------------------------------------

# Reuses the repo-wide subprocess-e2e recursion-guard convention (see
# tests/integration/test_e2h_be10_ppr_subprocess_gate.py,
# tests/eval/test_e2e_graph_eval_gate_v2.py, tests/eval/test_code_lane_eval_gate.py)
# rather than inventing a new env var name.
_RECURSION_GUARD_ENV = "_ARCHON_E2E_SUBPROCESS"

# Number of tests in tests/smoke/ that pass outright inside the child run.
# Conditional skips that reduce the count:
# - 1 recursion-guard skip: test_full_smoke_suite_passes itself
# - 1 leidenalg/gliner importorskip: test_e2e_graph_build_communities_wait_against_server
# - 1 smoke_server_graph_enabled consumer in test_conftest.py (same importorskip)
# - 5 SMOKE_NO_TIMING-gated tests (skipped only when that env var is set)
# - 1 opt-in test_e2e_explain_cli_stop_message_against_a_hung_server (skipped unless ARCHON_SEARCH_RUN_EXPLAIN_STOP_SMOKE=1)
# Measured on a machine with graph extras installed (T-8 of the keys slice, after the four ``test_e2e_*`` tests of
# ``test_keys.py`` landed): the child run (which skips this test and the opt-in explain-stop test) reports 121 passed, 2 skipped, 1 xpassed.
# Conservative floor of 113 guards against a subset-collection regression that silently drops more than a handful of tests (8 below the measured 121, one beyond the 7 env-dependent skips that can still lower that count: the graph-extra pair and the 5 timing tests)
# while tolerating the environment-dependent skips above (graph extra absent, timing tests gated).
_EXPECTED_MIN_PASSED = 113

# Child budget: fixture startup (90s per health/ready poll phase + 60s ingest job poll,
# tests/smoke/conftest.py) plus ~120 tests, several of which spawn their own
# `uv run archon-search` subprocess (each paying its own cold-start cost).
# Measured wall-clock on this machine (T-8 of the keys slice, with the four ``test_keys.py`` tests, serialized
# on a quiet machine): ~340s (338s in pytest, 340s end to end; the T-7 measurement of the job resume and cancel slice was ~380s, so the run-to-run
# spread is about 40s). The headroom rule keeps the existing 580s bound because of that observed ~40s spread: it
# leaves ~240s (about 1.7x) over the measured run and stays under the 600s foreground Bash ceiling this test may run inside.
_CHILD_SUITE_TIMEOUT_S = 580


@pytest.mark.skipif(
    os.environ.get(_RECURSION_GUARD_ENV) == "1",
    reason="recursion guard: this test is itself running inside the nested "
    "child suite it spawned",
)
def test_full_smoke_suite_passes() -> None:
    """Run the full ``tests/smoke/`` suite as a child subprocess and confirm
    every test passes or xfails correctly (T-1).

    Runs serially to avoid nested xdist worker pools, and with ``--no-cov``
    (matching the documented manual smoke-run command). ``PYTEST_ADDOPTS`` is
    cleared so the outer runner's own addopts cannot mask the child run.

    Uses ``-o addopts=`` (not ``-p no:xdist``) to override the ini's
    ``addopts``: the ini bakes in ``-n 8 --dist=loadgroup`` (xdist flags), and
    disabling the xdist plugin outright makes pytest reject those flags as
    unrecognized before collection even starts (matches the documented
    ``test_smoke_excluded_from_default_run`` gotcha above). This also strips
    the ini's ``-m "not smoke"`` filter, which is harmless here — no test in
    ``tests/smoke/`` actually carries a ``@pytest.mark.smoke`` marker (the
    default run excludes the directory solely via ``norecursedirs``), so
    that half of the filter was never load-bearing for this child anyway.

    The child suite includes this very test module — the recursion guard
    env var (set only in the child's environment) makes this exact test
    skip inside that nested run so it does not spawn a further child.

    Assertions (in order):
    - the child process exits 0 (all tests passed or xfailed);
    - no xdist workers were spawned in the child (OOM guard, matches the
      established pattern in ``test_e2h_be10_ppr_subprocess_gate.py``);
    - no "server did not stop cleanly" line appears anywhere in the
      captured output (S14 teardown must be clean, no SIGKILL escalation);
    - at least ``_EXPECTED_MIN_PASSED`` tests passed — a floor that guards
      against a subset-collection regression silently passing this gate
      (returncode 0 alone does not prove the whole suite ran: a collection
      error that drops most tests still exits 0 on the surviving subset);
    - no nonzero "failed"/"error(s)" count appears in the summary line;
    - ``test_collection_info_no_repr`` (S4) passes: it reports neither ``XFAIL``
      nor ``FAILED`` (bug-007 is fixed and its ``xfail`` marker is gone);
    - the ``test_top_k.py`` tests ran: the module name appears in the output;
    - the three cross-interface ``test_e2e_swc_*`` tests of ``test_search_with_context.py`` each report PASSED;
    - the five ``test_e2e_explain_*`` tests of ``test_explain.py`` each report PASSED;
    - the six ``test_e2e_route_*`` tests of ``test_route.py`` each report PASSED;
    - the eleven ``test_e2e_*`` tests of ``test_jobs.py`` each report PASSED;
    - the seventeen ``test_e2e_*`` tests of ``test_job_resume_cancel.py`` each report PASSED;
    - the four ``test_e2e_*`` tests of ``test_keys.py`` each report PASSED.
    """
    child_env = {
        **os.environ,
        _RECURSION_GUARD_ENV: "1",
        "PYTEST_ADDOPTS": "",
    }

    try:
        result = subprocess.run(
            ["uv", "run", "pytest", "tests/smoke/", "--no-cov", "-o", "addopts=", "-v"],
            env=child_env,
            capture_output=True,
            text=True,
            timeout=_CHILD_SUITE_TIMEOUT_S,
            cwd=REPO_ROOT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(
            f"full smoke suite timed out after {_CHILD_SUITE_TIMEOUT_S}s\n"
            f"--- stdout ---\n{exc.stdout}\n--- stderr ---\n{exc.stderr}"
        )

    output = result.stdout + result.stderr
    assert result.returncode == 0, (
        f"full smoke suite failed (returncode={result.returncode}):\n{output}"
    )
    assert "[gw" not in output, (
        "child subprocess appears to have spawned xdist workers despite "
        f"'-o addopts=' — critical OOM risk, check the addopts override:\n{output}"
    )
    assert "server did not stop cleanly" not in output, (
        "teardown required SIGKILL escalation — SIGTERM teardown must be clean:\n"
        f"{output}"
    )
    passed_match = re.search(r"(\d+) passed", output)
    assert passed_match and int(passed_match.group(1)) >= _EXPECTED_MIN_PASSED, (
        f"expected at least {_EXPECTED_MIN_PASSED} passed tests (subset-collection "
        f"regression?):\n{output}"
    )
    assert not re.search(r"\d+ failed", output), (
        f"child suite reported one or more failed tests:\n{output}"
    )
    # Matches pytest's own summary-line error count ("1 error"/"2 errors" in
    # the final "== N passed, ... in Xs ==" line), not a bare "error"
    # substring — several smoke tests legitimately exercise error paths and
    # have "error" in their name or asserted output (e.g.
    # test_startup_failure_error_includes_stderr, S6's "Error contacting
    # server" assertion), which would false-positive on a naive substring
    # check even on a fully green run.
    assert not re.search(r"\d+ errors?\b", output), (
        f"child suite reported one or more errors:\n{output}"
    )
    # brief 350: test_collection_info_no_repr is no longer xfail — it passes cleanly.
    assert "test_collection_info_no_repr" in output, (
        "positive control failed: the test name is missing from the "
        "output (child run uses -v so test names must appear)"
    )
    assert not re.search(r"test_collection_info_no_repr\b.*\bXFAIL\b", output), (
        "test_collection_info_no_repr is still marked xfail — "
        "brief 350 removed the xfail marker (bug-007 fixed):\n"
        f"{output}"
    )
    assert not re.search(r"test_collection_info_no_repr\b.*\bFAILED\b", output), (
        f"test_collection_info_no_repr reported as FAILED:\n{output}"
    )
    assert "test_top_k.py" in output, (
        f"positive control failed: the top_k smoke module is missing from the output:\n{output}"
    )
    for swc_test in (
        "test_e2e_swc_same_hits_neighbours_and_derived_fields_on_rest_mcp_and_cli_json",
        "test_e2e_swc_top_k_n_returns_n_hits_with_neighbours_on_rest_and_cli",
        "test_e2e_swc_cli_human_mode_shows_neighbour_lines_with_exit_0_and_json_stdout_parses_with_empty_stderr",
    ):
        assert re.search(rf"{swc_test}\w*\s+PASSED", output), (
            f"positive control failed: {swc_test} did not report PASSED in the output:\n{output}"
        )
    for explain_test in (
        "test_e2e_explain_pinned_same_answer_on_rest_mcp_and_cli_json",
        "test_e2e_explain_routed_returns_routing_on_every_interface",
        "test_e2e_explain_fanout_has_empty_collection_null_routing_and_stage_timings",
        "test_e2e_explain_top_k_one_returns_near_misses_without_text_or_acl_gate_on_every_interface",
        "test_e2e_explain_cli_human_mode_exits_zero_with_clean_output",
    ):
        assert re.search(rf"{explain_test}\w*\s+PASSED", output), (
            f"positive control failed: {explain_test} did not report PASSED in the output:\n{output}"
        )
    for route_test in (
        "test_e2e_route_cli_human_mode_exits_zero_with_clean_output",
        "test_e2e_route_cli_json_stdout_parses_and_has_the_four_fields",
        "test_e2e_route_cli_prints_the_read_timeout_line_against_a_hung_server",
        "test_e2e_route_cli_prints_the_server_504_message_and_the_hint",
        "test_e2e_route_same_four_fields_on_rest_mcp_and_cli_json",
        "test_e2e_route_blank_query_and_slots_zero_are_rejected_on_every_interface",
    ):
        # The two fake-server tests are parametrised, so their node id carries a ``[True]``/``[False]`` suffix.
        assert re.search(rf"{route_test}(\[[^\]]*\])?\s+PASSED", output), (
            f"positive control failed: {route_test} did not report PASSED in the output:\n{output}"
        )
    for jobs_test in (
        "test_e2e_mcp_get_job_equals_rest_for_a_terminal_job",
        "test_e2e_cli_jobs_show_json_equals_rest_and_mcp_for_the_same_job",
        "test_e2e_cli_jobs_status_is_an_unknown_command",
        "test_e2e_mcp_list_jobs_filters_and_pages_like_rest",
        "test_e2e_mcp_list_jobs_rejects_one_bad_value_per_filter_with_the_allowed_values",
        "test_e2e_rest_rejects_one_bad_value_per_filter_and_a_bad_cursor_with_the_text",
        "test_e2e_rest_filters_metadata_reindex_and_returns_the_same_ids_as_list_jobs",
        "test_e2e_rest_unknown_job_id_is_404_job_not_found_like_mcp",
        "test_e2e_list_same_ids_order_and_total_on_rest_mcp_and_cli_json",
        "test_e2e_cli_jobs_list_text_prints_full_ids_footer_and_no_escape_and_an_id_works_in_jobs_show",
        "test_e2e_cli_jobs_list_rejects_a_bad_kind_with_the_server_message_exit_1",
    ):
        # test_jobs.py tests may be parametrised, so the node id may carry a ``[...]`` suffix.
        assert re.search(rf"{jobs_test}(\[[^\]]*\])?\s+PASSED", output), (
            f"positive control failed: {jobs_test} did not report PASSED in the output:\n{output}"
        )
    for resume_cancel_test in (
        "test_e2e_mcp_resume_of_a_failed_import_answers_queued",
        "test_e2e_mcp_resume_with_the_archive_unlinked_answers_source_not_found",
        "test_e2e_mcp_resume_of_a_done_export_names_done",
        "test_e2e_mcp_resume_and_cancel_of_an_unknown_id_answer_not_found",
        "test_e2e_mcp_cancel_of_a_done_export_returns_it_unchanged",
        "test_e2e_mcp_resume_then_cancel_straight_away_ends_cancelled",
        "test_e2e_rest_resume_of_a_failed_import_equals_the_mcp_body_minus_updated_at",
        "test_e2e_rest_resume_errors_are_detail_bodies",
        "test_e2e_rest_cancel_of_a_done_export_answers_200_unchanged_and_unknown_id_404",
        "test_e2e_cli_jobs_resume_json_equals_rest_and_mcp_for_one_failed_job_each",
        "test_e2e_cli_jobs_resume_text_mode_prints_the_detail_exit_0",
        "test_e2e_cli_jobs_resume_errors_print_server_text_exit_1",
        "test_e2e_cli_jobs_resume_wait_on_a_job_that_fails_again_exits_1",
        "test_e2e_cli_jobs_cancel_of_a_done_export_prints_already_done_exit_0_and_repeat_cancel_has_no_already_line",
        "test_e2e_resume_then_cancel_on_each_interface_agree_with_get_job_and_jobs_show",
        "test_e2e_cli_jobs_cancel_wait_on_a_just_resumed_job_exits_0",
        "test_e2e_mcp_tools_list_names_resume_job_and_cancel_job_with_31_tools",
    ):
        # The unknown-id test is parametrised over the tool, so its node id carries a ``[...]`` suffix.
        assert re.search(rf"{resume_cancel_test}(\[[^\]]*\])?\s+PASSED", output), (
            f"positive control failed: {resume_cancel_test} did not report PASSED in the output:\n{output}"
        )
    for keys_test in (
        "test_e2e_cli_key_create_admin_streams_the_token_alone_on_stdout_and_its_teardown_revoke_makes_the_token_401",
        "test_e2e_cli_key_create_admin_with_and_without_expires_prints_the_warning_only_without_it",
        "test_e2e_cli_key_revoke_then_a_rest_call_with_the_revoked_token_is_401",
        "test_e2e_rotate_with_the_env_key_set_answers_the_conflict_on_rest_mcp_and_the_cli",
    ):
        # The tests may be parametrised, so the node id may carry a ``[...]`` suffix.
        assert re.search(rf"{keys_test}(\[[^\]]*\])?\s+PASSED", output), (
            f"positive control failed: {keys_test} did not report PASSED in the output:\n{output}"
        )
