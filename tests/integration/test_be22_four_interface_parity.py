"""BE-22 (interface-parity 01-SEARCH, S1): REST, MCP, the CLI ``--json`` and the OpenAI shim agree on one real app.

One ``make_real_app`` with MCP and the shim enabled, a real store holding one seeded collection, and the same query and
collection sent through each interface.  The CLI runs through the in-process bridge, so it reaches the same app as REST
(it proxies ``POST /search``); MCP is called over JSON-RPC and the shim over ``/v1/chat/completions``.  The store and the
pipeline are real; the model backends are the suite's autouse stand-ins (``tests/conftest.py``: zero vectors, a uniform
rerank score), so the ranking comes from full-text search, and RAG Fusion's LLM is a loopback fake model server.

Run with:
    uv run pytest tests/integration/test_be22_four_interface_parity.py --no-cov
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.jobs_cmd import list_cmd as cli_jobs_list
from archon_search.cli.jobs_cmd import show_cmd as cli_jobs_show
from archon_search.cli.route import route as cli_route
from archon_search.cli.search import search as cli_search
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.store import _EVICTION_DAYS
from archon_search.services.jobs_command import (
    KIND_NOT_ALLOWED_DETAIL,
    SOURCE_NOT_ALLOWED_DETAIL,
    STATUS_NOT_ALLOWED_DETAIL,
)
from archon_search.services.jobs_service import CURSOR_STALE_DETAIL
from archon_search.types import ExportJob, ImportJob, JobStatus
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests._fake_model_server import FakeModelServer, keep_loopback_out_of_proxies
from tests.integration.conftest import (
    JOBS_FILE_NAME,
    ingest_doc,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("openai_shim")]

_COLLECTION = "be22-parity"
_MISSING_COLLECTION = "be22-missing"
_QUERY = "widget"
_FILE_TYPE = "md"
_SHIM_MODEL = "archon-search"
# (source path, text): the first is visible through its ACL, the second carries none, the third is hidden from the
# caller's namespace by its frontmatter ACL, the fourth is not a Markdown file.
_DOCUMENTS = (
    (
        "/corpus/be22/alpha-widgets.md",
        f"---\n_acl:\n  - {DEFAULT_NAMESPACE}\n---\n# Widgets\n\nThe widget factory builds a widget every minute.\n"
        + "Each widget is tested twice, and every widget leaves the factory labelled.\n",
    ),
    (
        "/corpus/be22/beta-widgets.md",
        "# Gadgets\n\nA gadget differs from a widget in size; the plant makes both on one line.\n",
    ),
    (
        "/corpus/be22/gamma-widgets.md",
        "---\n_acl:\n  - other-team\n---\n# Sprockets\n\nSprockets turn, and a widget rarely does.\n",
    ),
    ("/corpus/be22/delta-widgets.txt", "Plain text about a widget; the file_type filter drops it.\n"),
)
_VISIBLE_PATHS = {_DOCUMENTS[0][0], _DOCUMENTS[1][0]}
_UNFILTERED_PATHS = _VISIBLE_PATHS | {_DOCUMENTS[3][0]}
_SOURCE_PATTERN = re.compile(r"\[Source: ([^\]]+)\]")
_BLANK_QUERY = "   "
# The shim answers a blank user message itself, before the service, with its own OpenAI 400.
_SHIM_NO_USER_MESSAGE_CODE = "no_user_message"
# The wire text and code of an unknown collection, pinned here (not imported) so a change of the source text fails a test.
_NOT_FOUND_DETAIL = "collection not found"
_NOT_FOUND_CODE = "not_found"
_VALIDATION_CODE = "validation_error"
# What the fake model server answers a RAG Fusion call with: one rewritten query per line.
_RAG_FUSION_REPLY = "widget factory output per minute\nhow often is each widget tested\nwidget labelling"

_REST_BODY: dict[str, Any] = {
    "collection": _COLLECTION,
    "query": _QUERY,
    "filters": {"file_type": _FILE_TYPE},
    "rag_fusion": True,
    "acl_context": True,
}
_MCP_ARGUMENTS: dict[str, Any] = {
    "query": _QUERY,
    "collection": _COLLECTION,
    "file_type": _FILE_TYPE,
    "rag_fusion": True,
    "acl_context": True,
}
_CLI_ARGUMENTS = (_QUERY, "--collection", _COLLECTION, "--file-type", _FILE_TYPE, "--rag-fusion", "--acl-context")


def _rag_fusion_toml(base_url: str) -> str:
    return f'[rag_fusion]\nenabled = true\nprovider = "ollama"\nmodel = "rag-model"\nollama_base_url = "{base_url}"\nollama_context_tokens = 8192\n'


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _seed(client: TestClient, api_key: str) -> None:
    for path, text in _DOCUMENTS:
        ingest_doc(client, _COLLECTION, text, path, api_key=api_key)


def _rest(client: TestClient, api_key: str, body: dict[str, Any]):
    return client.post("/search", json=body, headers=_headers(api_key))


def _cli_json(cli: CliBridge, *args: str) -> tuple[int, dict[str, Any] | None, str]:
    """Run ``search ... --json``; return the exit code, the parsed stdout (``None`` after a failure) and stderr."""
    run = cli.invoke(cli_search, [*args, "--json"])
    payload = json.loads(run.stdout) if run.exit_code == 0 else None
    return run.exit_code, payload, run.stderr


def _chat(client: TestClient, api_key: str, model: str, content: str):
    body = {"model": model, "messages": [{"role": "user", "content": content}]}
    return client.post("/v1/chat/completions", json=body, headers=_headers(api_key))


def _shim_sources(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return _SOURCE_PATTERN.findall(response.json()["choices"][0]["message"]["content"])


def test_rest_mcp_and_cli_return_the_same_ordered_results_and_derived_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: ordered results, ``embedding_model``, ``rag_fusion_*``, ``applied_filters`` and the per-result ``acl_gate`` agree.

    Every derived field is made non-default so a dropped mapping cannot hide behind a schema default: RAG Fusion runs
    against a loopback fake model server, a ``file_type`` filter is applied, ``acl_context`` asks for the gates and one
    seeded document is hidden from the caller's namespace (``acl_filtered``).  The CLI proxies ``POST /search``, so its
    row proves the flag-to-request mapping and the pass-through, not a second service run: the dropped-flag control at
    the end shows it really sends what it is given.
    """
    keep_loopback_out_of_proxies(monkeypatch)
    with FakeModelServer(reply_text=_RAG_FUSION_REPLY) as model_server, make_real_app(
        tmp_path,
        monkeypatch,
        mcp_enabled=True,
        openai_shim_enabled=True,
        toml_content=_rag_fusion_toml(model_server.base_url),
    ) as (client, cfg, api_key):
        _seed(client, api_key)
        # Warm the collection's embedder so no cold-embedder degrade skews one interface's ranking.
        assert _rest(client, api_key, {"collection": _COLLECTION, "query": _QUERY}).status_code == 200

        rest = _rest(client, api_key, _REST_BODY)
        assert rest.status_code == 200, rest.text
        expected = rest.json()
        repeated = _rest(client, api_key, _REST_BODY)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json() == expected, "REST must answer stably, or the cross-interface equality proves nothing"
        session_id = mcp_initialize(client, api_key)
        mcp = mcp_tool_call(client, api_key, session_id, "search", _MCP_ARGUMENTS)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            cli_exit, cli_payload, cli_stderr = _cli_json(cli, *_CLI_ARGUMENTS)
            _, without_acl_context, _ = _cli_json(cli, *(arg for arg in _CLI_ARGUMENTS if arg != "--acl-context"))

    # The scenario is not degenerate: non-default derived values, a real ranking, a gate on every visible hit.
    assert {hit["source_path"] for hit in expected["results"]} == _VISIBLE_PATHS
    assert expected["rag_fusion_applied"] is True and expected["rag_fusion_attempted"] is True
    assert expected["rag_fusion_queries_used"] > 1
    assert expected["acl_filtered"] is True
    assert expected["applied_filters"]["file_type"] == _FILE_TYPE
    assert expected["embedding_model"] == cfg.embedding_model
    assert [hit["acl_gate"]["allowed_principals"] for hit in expected["results"]] == [[DEFAULT_NAMESPACE], None]
    assert cli_exit == 0, cli_stderr
    # The whole body, not a field list: the three interfaces carry one field set with one set of values, in one order.
    assert mcp == expected
    assert cli_payload == expected
    assert without_acl_context is not None
    assert all(hit["acl_gate"] is None for hit in without_acl_context["results"])


def test_error_codes_agree_across_rest_mcp_cli_and_shim_for_not_found_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: an unknown collection and a blank query are the same error kind everywhere, each in its adapter's wire form.

    The shim agrees for ``not_found`` through the service.  For a blank query it answers with its own OpenAI 400 before
    the service is reached (an adapter policy, ``routes_openai_shim.py``), so that row pins the shim's wire form only.
    """
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, openai_shim_enabled=True) as (client, _cfg, api_key):
        _seed(client, api_key)
        session_id = mcp_initialize(client, api_key)

        rest_not_found = _rest(client, api_key, {"collection": _MISSING_COLLECTION, "query": _QUERY})
        mcp_not_found = mcp_tool_call(
            client, api_key, session_id, "search", {"query": _QUERY, "collection": _MISSING_COLLECTION}
        )
        shim_not_found = _chat(client, api_key, f"{_SHIM_MODEL}/{_MISSING_COLLECTION}", _QUERY)

        rest_blank = _rest(client, api_key, {"collection": _COLLECTION, "query": _BLANK_QUERY})
        mcp_blank = mcp_tool_call(client, api_key, session_id, "search", {"query": _BLANK_QUERY, "collection": _COLLECTION})
        shim_blank = _chat(client, api_key, f"{_SHIM_MODEL}/{_COLLECTION}", _BLANK_QUERY)

        with cli_against_app(client, api_key, monkeypatch) as cli:
            cli_not_found = cli.invoke(cli_search, [_QUERY, "--collection", _MISSING_COLLECTION, "--json"])
            cli_blank = cli.invoke(cli_search, [_BLANK_QUERY, "--collection", _COLLECTION, "--json"])

    # not_found: one kind, four wire forms.
    assert rest_not_found.status_code == 404
    assert rest_not_found.json() == {"detail": _NOT_FOUND_DETAIL}
    assert mcp_not_found == {"error": _NOT_FOUND_DETAIL, "code": _NOT_FOUND_CODE}
    assert (cli_not_found.exit_code, cli_not_found.stdout) == (1, "")
    assert f"Error: {_NOT_FOUND_DETAIL}\n" in cli_not_found.stderr
    assert shim_not_found.status_code == 404
    assert shim_not_found.json() == {
        "error": {
            "message": f"The model '{_SHIM_MODEL}/{_MISSING_COLLECTION}' does not exist.",
            "type": "invalid_request_error",
            "param": None,
            "code": None,
        }
    }

    # validation: REST's 422 list, MCP's coded dict, the CLI's one error line, the shim's own OpenAI 400.
    assert rest_blank.status_code == 422
    rest_message = rest_blank.json()["detail"][0]["msg"]
    assert mcp_blank["code"] == _VALIDATION_CODE
    assert mcp_blank["error"]
    assert mcp_blank["error"] in rest_message
    assert (cli_blank.exit_code, cli_blank.stdout) == (1, "")
    assert cli_blank.stderr.startswith("Error: ")
    assert mcp_blank["error"] in cli_blank.stderr
    assert shim_blank.status_code == 400
    assert shim_blank.json()["error"]["code"] == _SHIM_NO_USER_MESSAGE_CODE


def test_shim_returns_the_same_ordered_sources_in_its_chat_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: the ``[Source: <path>]`` order of the shim's chat text equals REST's ``source_path`` order."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, openai_shim_enabled=True) as (client, _cfg, api_key):
        _seed(client, api_key)
        warm_up = _rest(client, api_key, {"collection": _COLLECTION, "query": _QUERY})
        rest = _rest(client, api_key, {"collection": _COLLECTION, "query": _QUERY})
        shim = _chat(client, api_key, f"{_SHIM_MODEL}/{_COLLECTION}", _QUERY)

    assert warm_up.status_code == 200 and rest.status_code == 200, (warm_up.text, rest.text)
    expected_sources = [hit["source_path"] for hit in rest.json()["results"]]
    assert expected_sources == [hit["source_path"] for hit in warm_up.json()["results"]], "REST must rank stably"
    assert set(expected_sources) == _UNFILTERED_PATHS
    assert _shim_sources(shim) == expected_sources


_ROUTE_FIELDS = {"pre_context", "pinned_names", "routable_names", "decomposer_invoked"}
_ROUTE_NO_THRESHOLD_TOML = "[routing]\nrouting_confidence_threshold = 0.0\n"
_ROUTE_BLANK_MESSAGE = "query must not be empty"


def test_route_returns_one_shape_on_rest_mcp_and_cli_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: ``POST /route``, the MCP ``route`` tool and ``route --json`` answer the same four fields from one service.

    The stubbed vectors are zero, so the ranking itself is not under test: the threshold is lowered to 0.0 so the
    seeded collection is routable, and the assertion is that the three interfaces return one body.  The MCP answer
    carries no ``code`` key (that key marks an error).
    """
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, toml_content=_ROUTE_NO_THRESHOLD_TOML
    ) as (client, _cfg, api_key):
        _seed(client, api_key)
        rest = client.post("/route", json={"query": _QUERY}, headers=_headers(api_key))
        assert rest.status_code == 200, rest.text
        session_id = mcp_initialize(client, api_key)
        mcp = mcp_tool_call(client, api_key, session_id, "route", {"query": _QUERY})
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(cli_route, [_QUERY, "--json"])

    expected = rest.json()
    assert set(expected) == _ROUTE_FIELDS
    assert expected["routable_names"] == [_COLLECTION]
    assert "code" not in mcp
    assert run.exit_code == 0, run.stderr
    assert mcp == expected
    assert json.loads(run.stdout) == expected


_ROUTE_MANY = ("be22-route-a", "be22-route-b", "be22-route-c", "be22-route-d")
_ROUTE_SLOTS = 2


def test_route_returns_the_same_block_and_cut_on_rest_mcp_and_cli_json_for_more_than_three_collections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1, S5: four routable collections and ``slots`` 2 give one non-null block, one cut and one flag on all three."""
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, toml_content=_ROUTE_NO_THRESHOLD_TOML
    ) as (client, _cfg, api_key):
        for name in _ROUTE_MANY:
            ingest_doc(client, name, f"{name} widget text", f"/corpus/be22/{name}.txt", api_key=api_key)
        rest = client.post("/route", json={"query": _QUERY, "slots": _ROUTE_SLOTS}, headers=_headers(api_key))
        assert rest.status_code == 200, rest.text
        session_id = mcp_initialize(client, api_key)
        mcp = mcp_tool_call(client, api_key, session_id, "route", {"query": _QUERY, "slots": _ROUTE_SLOTS})
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(cli_route, [_QUERY, "--slots", str(_ROUTE_SLOTS), "--json"])

    expected = rest.json()
    assert expected["decomposer_invoked"] is True
    assert expected["pre_context"].startswith("<search_collections>")
    assert len(expected["routable_names"]) == _ROUTE_SLOTS
    assert set(expected["routable_names"]) <= set(_ROUTE_MANY)
    assert run.exit_code == 0, run.stderr
    assert mcp == expected
    assert json.loads(run.stdout) == expected


def test_route_blank_query_is_rejected_on_every_interface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S7: a blank query is REST 400, MCP ``validation_error`` and CLI exit 1 with the message, all from the service."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        rest = client.post("/route", json={"query": _BLANK_QUERY}, headers=_headers(api_key))
        session_id = mcp_initialize(client, api_key)
        mcp = mcp_tool_call(client, api_key, session_id, "route", {"query": _BLANK_QUERY})
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(cli_route, [_BLANK_QUERY, "--json"])

    assert rest.status_code == 400
    assert rest.json() == {"detail": _ROUTE_BLANK_MESSAGE}
    assert mcp == {"error": _ROUTE_BLANK_MESSAGE, "code": _VALIDATION_CODE}
    assert (run.exit_code, run.stdout) == (1, "")
    assert _ROUTE_BLANK_MESSAGE in run.stderr


# The wire texts below are imported from the service that owns them; their wording is pinned in
# tests/services/test_jobs_command.py and tests/services/test_jobs_service.py.
_JOB_FIELDS = {
    "job_id", "status", "created_at", "updated_at", "result", "error", "namespace", "progress", "source",
    "source_path", "collection", "retry_count", "output_path", "archive_path", "kind", "migrations_applied",
    "backup_confirmed", "job_type",
}
_JOB_COUNT = 4
_JOB_SPACING_MINUTES = 5
_JOB_PAGE_SIZE = 2
_EXPORT_KIND = "export"
_IMPORT_KIND = "import"
_JOB_COLLECTION = "docs"
_UNKNOWN_KIND = "no-such-kind"
_UNKNOWN_STATUS = "no-such-status"
_UNKNOWN_SOURCE = "no-such-source"
_UNKNOWN_CURSOR = "no-such-job"
_SEEDED_RESULT = {"archive_path": "/exports/docs.tar.gz", "documents": 3}
_SEEDED_PROGRESS = {"processed": 3, "total": 3, "phase": "done"}
_SURVIVOR_COUNT = 2
_RELOAD_JOB_COUNT = 3


def _seed_done_exports(client: TestClient, tmp_path: Path, count: int = _JOB_COUNT, **fields: Any) -> list[str]:
    """Create *count* DONE exports of the default namespace five minutes apart (recent: the store evicts old jobs); oldest first.

    A job created DONE is never claimed by the scheduler, so its body cannot change between the three reads.
    """
    start = datetime.now(UTC) - timedelta(minutes=(count + 1) * _JOB_SPACING_MINUTES)
    ids: list[str] = []
    for index in range(count):
        stamp = (start + timedelta(minutes=index * _JOB_SPACING_MINUTES)).isoformat()
        job = ExportJob(
            job_id=str(uuid.uuid4()),
            status=JobStatus.DONE,
            created_at=stamp,
            updated_at=stamp,
            namespace=DEFAULT_NAMESPACE,
            collection=_JOB_COLLECTION,
            output_path=str(tmp_path / f"out-{index}.tar"),
            tmp_path=str(tmp_path / f"out-{index}.tmp"),
            **fields,
        )
        ids.append(client.app.state.job_store.create_job(job).job_id)
    return ids


def _seed_failed_import(client: TestClient) -> str:
    """Create a FAILED import, newer than every seeded export: a ``kind=export`` or ``status=DONE`` filter must leave it out."""
    stamp = datetime.now(UTC).isoformat()
    job = ImportJob(
        job_id=str(uuid.uuid4()),
        status=JobStatus.FAILED,
        created_at=stamp,
        updated_at=stamp,
        namespace=DEFAULT_NAMESPACE,
        collection=_JOB_COLLECTION,
        error="archive missing",
    )
    return client.app.state.job_store.create_job(job).job_id


def _cli_jobs_list_json(cli: CliBridge, *flags: str) -> Any:
    """Run ``jobs list ... --json`` and return the bridge's result (exit code, stdout, stderr)."""
    return cli.invoke(cli_jobs_list, [*flags, "--json"])


def test_job_returns_one_body_on_rest_mcp_and_cli_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: ``GET /jobs/{id}``, the MCP ``get_job`` tool and ``jobs show --json`` answer the same 18 fields.

    The job carries a ``result`` object and a ``progress`` object, so nested values are compared too.  The MCP answer
    carries no ``code`` key (that key marks an error).
    """
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        job_id = _seed_done_exports(client, tmp_path, 1, result=_SEEDED_RESULT, progress=_SEEDED_PROGRESS)[0]
        rest = client.get(f"/jobs/{job_id}", headers=_headers(api_key))
        assert rest.status_code == 200, rest.text
        session_id = mcp_initialize(client, api_key)
        mcp = mcp_tool_call(client, api_key, session_id, "get_job", {"job_id": job_id})
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(cli_jobs_show, [job_id, "--json"])

    expected = rest.json()
    assert set(expected) == _JOB_FIELDS
    assert expected["job_id"] == job_id
    assert expected["result"] == _SEEDED_RESULT
    assert expected["progress"] == _SEEDED_PROGRESS
    assert "code" not in mcp
    assert mcp == expected
    assert run.exit_code == 0, run.stderr
    assert json.loads(run.stdout) == expected


def test_filtered_and_paged_lists_return_the_same_ids_order_and_total_on_all_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2: a kind filter paged by two, then a status filter, list the same ids, order and total on all three.

    A FAILED import is the newest job; the ``export`` and ``DONE`` filters must leave it out, the ``FAILED`` one must keep it.
    """
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        oldest_first = _seed_done_exports(client, tmp_path)
        import_id = _seed_failed_import(client)
        session_id = mcp_initialize(client, api_key)

        def _all_three(
            cli: CliBridge, query: list[tuple[str, str]], arguments: dict[str, Any], flags: list[str]
        ) -> dict[str, Any]:
            rest = client.get("/jobs", params=query, headers=_headers(api_key))
            assert rest.status_code == 200, rest.text
            mcp = mcp_tool_call(client, api_key, session_id, "list_jobs", arguments)
            run = _cli_jobs_list_json(cli, *flags)
            assert "code" not in mcp
            assert run.exit_code == 0, run.stderr
            assert mcp == rest.json()
            assert json.loads(run.stdout) == rest.json()
            return rest.json()

        with cli_against_app(client, api_key, monkeypatch) as cli:
            seen: list[str] = []
            cursor: str | None = None
            for _page in range(_JOB_COUNT):
                query = [("kind", _EXPORT_KIND), ("limit", str(_JOB_PAGE_SIZE))]
                arguments: dict[str, Any] = {"kind": [_EXPORT_KIND], "limit": _JOB_PAGE_SIZE}
                flags = ["--kind", _EXPORT_KIND, "--limit", str(_JOB_PAGE_SIZE)]
                if cursor:
                    query.append(("cursor", cursor))
                    arguments["cursor"] = cursor
                    flags += ["--cursor", cursor]
                page = _all_three(cli, query, arguments, flags)
                assert page["total"] == _JOB_COUNT
                seen += [item["job_id"] for item in page["items"]]
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            else:
                pytest.fail("the kind=export listing never reached its last page")
            done = _all_three(cli, [("status", "DONE")], {"status": ["DONE"]}, ["--status", "DONE"])
            failed = _all_three(cli, [("status", "FAILED")], {"status": ["FAILED"]}, ["--status", "FAILED"])

    assert seen == oldest_first[::-1]
    assert [item["job_id"] for item in done["items"]] == oldest_first[::-1]
    assert [item["job_id"] for item in failed["items"]] == [import_id]
    assert failed["total"] == 1


def test_a_bad_filter_and_a_bad_cursor_are_rejected_on_every_interface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10, S11: REST ``422``, MCP ``validation_error`` and CLI exit 1 carry the service's allowed-values and restart texts."""
    rejected = (
        ("kind", _UNKNOWN_KIND, KIND_NOT_ALLOWED_DETAIL),
        ("status", _UNKNOWN_STATUS, STATUS_NOT_ALLOWED_DETAIL),
        ("source", _UNKNOWN_SOURCE, SOURCE_NOT_ALLOWED_DETAIL),
        ("kind", "", KIND_NOT_ALLOWED_DETAIL),
        ("cursor", _UNKNOWN_CURSOR, CURSOR_STALE_DETAIL),
    )
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        _seed_done_exports(client, tmp_path)
        session_id = mcp_initialize(client, api_key)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            for name, value, text in rejected:
                rest = client.get("/jobs", params={name: value}, headers=_headers(api_key))
                argument = value if name == "cursor" else [value]
                mcp = mcp_tool_call(client, api_key, session_id, "list_jobs", {name: argument})
                run = _cli_jobs_list_json(cli, f"--{name}", value)
                assert (rest.status_code, rest.json()) == (422, {"detail": text}), (name, value)
                assert mcp == {"error": text, "code": _VALIDATION_CODE}, (name, value)
                assert (run.exit_code, run.stdout) == (1, ""), (name, value)
                assert text in run.stderr, (name, value)


def _back_date_job(jobs_file: Path, job_id: str) -> None:
    """Rewrite *job_id*'s ``updated_at`` in the jobs file to just past the store's eviction age."""
    stale = (datetime.now(UTC) - timedelta(days=_EVICTION_DAYS + 1)).isoformat()
    records = json.loads(jobs_file.read_text())
    matching = [record for record in records if record["job_id"] == job_id]
    assert len(matching) == 1
    matching[0]["updated_at"] = stale
    jobs_file.write_text(json.dumps(records))


def test_after_a_store_reload_survivors_list_the_same_and_a_stale_cursor_is_rejected_on_all_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S38, S11: a second app on the same ``tmp_path`` reloads the jobs file and evicts the aged terminal job.

    The cursor taken before the reload names the evicted job, so every interface rejects it with the restart text, and
    the survivors list in the same order with the same ``total`` on all three.
    """
    jobs_file = tmp_path / JOBS_FILE_NAME
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        oldest, middle, newest = _seed_done_exports(client, tmp_path, _RELOAD_JOB_COUNT)
        before = client.get("/jobs", params={"limit": _JOB_PAGE_SIZE}, headers=_headers(api_key)).json()
    assert [item["job_id"] for item in before["items"]] == [newest, middle]
    assert before["next_cursor"] == middle
    _back_date_job(jobs_file, middle)

    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        rest = client.get("/jobs", headers=_headers(api_key))
        assert rest.status_code == 200, rest.text
        # The second app really loaded the first one's file: its survivors are there, the evicted job is not.
        assert [item["job_id"] for item in rest.json()["items"]] == [newest, oldest]
        assert rest.json()["total"] == _SURVIVOR_COUNT
        session_id = mcp_initialize(client, api_key)
        mcp = mcp_tool_call(client, api_key, session_id, "list_jobs", {})
        stale_rest = client.get("/jobs", params={"cursor": middle}, headers=_headers(api_key))
        stale_mcp = mcp_tool_call(client, api_key, session_id, "list_jobs", {"cursor": middle})
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = _cli_jobs_list_json(cli)
            stale_cli = _cli_jobs_list_json(cli, "--cursor", middle)

    assert mcp == rest.json()
    assert run.exit_code == 0, run.stderr
    assert json.loads(run.stdout) == rest.json()
    assert (stale_rest.status_code, stale_rest.json()) == (422, {"detail": CURSOR_STALE_DETAIL})
    assert stale_mcp == {"error": CURSOR_STALE_DETAIL, "code": _VALIDATION_CODE}
    assert (stale_cli.exit_code, stale_cli.stdout) == (1, "")
    assert CURSOR_STALE_DETAIL in stale_cli.stderr
