"""Session-scoped fixture that spawns a real ``archon-search serve`` subprocess.

Shared by every module in ``tests/smoke/`` — a single server subprocess is
started once per test session, pre-seeded with a tiny real corpus, and torn
down at session end. See ``Documentation/Backlog/2026-07-15-010-live-smoke-test-team-plan.md``
(contract C1 — SmokeServerProcess) for the full startup/teardown contract this
fixture implements.

Helper functions (``_free_port``, ``_start_server``, ``_poll_health_and_ready``,
``_seed_corpus``) are module-level so they can be exercised directly by
``tests/smoke/test_conftest.py`` without going through the fixture.

``smoke_server`` writes ``[hyde]`` and ``[rag_fusion]`` pointing at the session-scoped ``smoke_fake_llm``
(a loopback ``FakeModelServer``), so the expansion path runs without a live provider (T-2), and enables
``[openai_shim]`` so the shim answers on the same server (T-3).

``smoke_server_graph_enabled`` (BE-9) is a second, separate session-scoped
fixture for tests needing ``[graph] enabled = true`` (e.g. the S3
``graph build-communities --wait`` e2e test) — kept off ``smoke_server``
itself so the graph feature stays off by default for the rest of the suite.
It ``importorskip``s gliner before starting the server (defensive: the ``graph``
extra is pulled into the ``dev`` group via its self-referencing
``archon-search[...,graph,code]`` entry in ``pyproject.toml``, but this guards
environments where that dev-group install was skipped) and seeds a
multi-entity corpus so the extracted graph is large enough for community
clustering.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import socket
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from tests._fake_model_server import FakeModelServer

# --- Timing budgets (seconds) ---
# /ready stays 503 until model warm-up AND the background model validation finish (S631);
# validation alone may spend ``validation_timeout_seconds`` (default 60 s) after its
# pre-probes, so this budget must exceed it in every mode, container or not.
_HEALTH_READY_TIMEOUT_S: float = 90.0
_JOB_POLL_TIMEOUT_S: float = 60.0
_POLL_INTERVAL_S: float = 0.5
_TEARDOWN_TIMEOUT_S: float = 10.0

_TERMINAL_JOB_STATUSES = {"DONE", "FAILED", "FAILED_EXPIRED", "CANCELLED"}

# Corpus files: each must contain real prose so ingestion produces > 0 chunks
# (empty files produce 0 chunks and mask the bug under test — see plan Data section).
_CORPUS_DOCS: dict[str, str] = {
    "doc1.txt": (
        "Archon Search is a hybrid retrieval server that combines dense vector "
        "search with full-text search to find relevant passages in a document "
        "collection. It uses a cross-encoder reranker to refine the top results."
    ),
    "doc2.txt": (
        "The router pre-ranks collections by comparing a query embedding against "
        "each collection's centroid vector. This lets a single query fan out "
        "across many collections without scoring every document up front."
    ),
    "doc3.txt": (
        "Chunking splits long documents into overlapping windows before they are "
        "embedded. Good chunk boundaries preserve enough context for the "
        "reranker to judge relevance without truncating the original sentence."
    ),
}


@dataclass(frozen=True)
class SmokeServer:
    """Handle to the running smoke-test server subprocess."""

    proc: subprocess.Popen
    port: int
    base_url: str
    api_key: str
    data_dir: Path
    corpus_dir: Path


def _free_port() -> int:
    """Bind to port 0 to obtain a free ephemeral port, then release it.

    No TOCTOU risk in practice for this fixture: the port is handed
    immediately to the subprocess we spawn next.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


#: What the session fake LLM answers by default: two lines, so RAG Fusion reads two query variants and HyDE embeds
#: the whole text as its hypothetical document.
FAKE_LLM_HYDE_AND_VARIANTS_REPLY: str = (
    "cross-encoder reranker scoring of retrieved chunks\n"
    "hybrid retrieval combining keyword and vector search"
)
FAKE_LLM_VARIANT_COUNT: int = len(FAKE_LLM_HYDE_AND_VARIANTS_REPLY.splitlines())
_FAKE_LLM_MODEL: str = "fake-model"


@pytest.fixture(scope="session")
def smoke_fake_llm() -> Iterator[FakeModelServer]:
    """Session-scoped loopback fake LLM that ``smoke_server``'s ``[hyde]``/``[rag_fusion]`` config points at.

    Started before ``smoke_server`` (which depends on it) so its port is known when the TOML is written.
    """
    with FakeModelServer(reply_text=FAKE_LLM_HYDE_AND_VARIANTS_REPLY) as server:
        yield server


def _write_fake_llm_config(data_dir: Path, llm_base_url: str) -> None:
    """Write ``[hyde]`` and ``[rag_fusion]`` pointing at the fake LLM, and ``[openai_shim] enabled = true``, to the path
    ``_subprocess_env`` points the subprocess at (``{data_dir}/archon-search.toml``), before the server starts."""
    section = f'enabled = true\nprovider = "ollama"\nmodel = "{_FAKE_LLM_MODEL}"\nollama_base_url = "{llm_base_url}"\n'
    (data_dir / "archon-search.toml").write_text(
        f"[hyde]\n{section}\n[rag_fusion]\n{section}num_queries = {FAKE_LLM_VARIANT_COUNT}\n\n[openai_shim]\nenabled = true\n"
    )


def _loopback_no_proxy(existing: str) -> str:
    """``existing`` with loopback appended, keeping the developer's own no-proxy hosts."""
    return ",".join(part for part in (existing, "127.0.0.1") if part)


def _subprocess_env(*, port: int, data_dir: Path, api_key: str) -> dict[str, str]:
    env = {
        **os.environ,
        "ARCHON_SEARCH_PORT": str(port),
        "ARCHON_SEARCH_DATA_DIR": str(data_dir),
        # Pin the config under the isolated data dir so an
        # ARCHON_SEARCH_CONFIG exported in the developer's shell never reaches the
        # subprocess (load_config() treats a missing file as "use defaults") —
        # without this, an operator TOML enabling e.g. [database].multilingual =
        # true with fasttext-predict uninstalled would make the smoke server fail
        # to start on that machine.
        "ARCHON_SEARCH_CONFIG": str(data_dir / "archon-search.toml"),
        # A developer's HTTP(S)_PROXY must not capture the server's calls to the loopback fake LLM.
        "NO_PROXY": _loopback_no_proxy(os.environ.get("NO_PROXY", "")),
        "no_proxy": _loopback_no_proxy(os.environ.get("no_proxy", "")),
        "ARCHON_SEARCH_API_KEY": api_key,
        "PYTEST_ADDOPTS": "",
    }
    # An operator's exported ARCHON_SEARCH_HOST / ARCHON_SEARCH_CONTAINER would otherwise leak in via
    # **os.environ above and change which interface serve mode binds to,
    # breaking the 127.0.0.1-default assumption the S15 bind-collision test
    # relies on. Force serve mode's native loopback default to always apply.
    env.pop("ARCHON_SEARCH_HOST", None)
    env.pop("ARCHON_SEARCH_CONTAINER", None)
    return env


def _spawn_server(env: dict[str, str]) -> subprocess.Popen:
    """Spawn ``archon-search serve`` with its model cache linked, in its own process group.

    ``uv run`` forwards SIGTERM to the server it starts, but SIGKILL cannot be
    forwarded: killing ``uv`` alone orphans the server, which keeps its port, its
    memory and the stderr pipe. A new session lets ``_kill_server`` SIGKILL the
    whole group.
    """
    _link_model_cache(Path(env["ARCHON_SEARCH_DATA_DIR"]))
    return subprocess.Popen(
        ["uv", "run", "archon-search", "serve"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )


def _kill_server(proc: subprocess.Popen) -> None:
    """SIGKILL the server's whole process group (see ``_spawn_server``)."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


def _start_server(*, port: int, data_dir: Path, api_key: str) -> subprocess.Popen:
    """Spawn ``archon-search serve`` and wait for it to become healthy+ready.

    Raises ``RuntimeError`` (message containing "server did not start" and the
    captured stderr) if the process exits early or ``/health``/``/ready`` do
    not succeed within ``_HEALTH_READY_TIMEOUT_S``.
    """
    proc = _spawn_server(_subprocess_env(port=port, data_dir=data_dir, api_key=api_key))

    base_url = f"http://127.0.0.1:{port}"
    try:
        _poll_health_and_ready(proc, base_url)
    except RuntimeError:
        _terminate(proc)
        raise
    return proc


def _poll_health_and_ready(proc: subprocess.Popen, base_url: str) -> None:
    """Poll GET /health then GET /ready until both succeed, or raise RuntimeError.

    /health is auth-exempt and returns 200 unconditionally once the app is up.
    /ready returns 503 (with a JSON body) until storage is initialised, the
    models check has left ``pending`` (warm-up and model validation finished) and
    the startup sync is done; success is `response.json()["ready"] is True`.
    """
    # Each phase gets its own full budget — otherwise a slow /health phase
    # would starve /ready of poll time within a single shared deadline.
    deadline = time.monotonic() + _HEALTH_READY_TIMEOUT_S

    # --- Phase 1: GET /health ---
    healthy = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise _startup_failure(proc, "process exited before /health succeeded")
        try:
            resp = httpx.get(f"{base_url}/health", timeout=2)
            if resp.status_code == 200:
                healthy = True
                break
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout):
            pass
        time.sleep(_POLL_INTERVAL_S)
    if not healthy:
        raise _startup_failure(proc, "server did not start: /health did not return 200 within timeout")

    # --- Phase 2: GET /ready ---
    # Fresh deadline: /health succeeding must not eat into /ready's budget.
    deadline = time.monotonic() + _HEALTH_READY_TIMEOUT_S
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise _startup_failure(proc, "process exited before /ready succeeded")
        try:
            resp = httpx.get(f"{base_url}/ready", timeout=2)
            if resp.json().get("ready") is True:
                ready = True
                break
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout):
            pass
        time.sleep(_POLL_INTERVAL_S)
    if not ready:
        raise _startup_failure(proc, "server did not start: /ready did not report ready=true within timeout")


def _startup_failure(proc: subprocess.Popen, reason: str) -> RuntimeError:
    """Build the RuntimeError raised on startup failure, capturing stderr.

    On the health/ready timeout path the server is still alive, so a bare
    ``communicate()`` would time out and yield empty stderr. Kill its process
    group first — the ``uv`` parent and the server holding the pipes — so the
    buffered output can be drained.
    """
    _kill_server(proc)
    stderr = ""
    try:
        _, stderr = proc.communicate(timeout=2)
    except (subprocess.TimeoutExpired, ValueError):
        pass
    return RuntimeError(f"server did not start: {reason}\n--- captured stderr ---\n{stderr}")


def _terminate(proc: subprocess.Popen) -> bool:
    """SIGTERM ``proc``, SIGKILL its process group after ``_TEARDOWN_TIMEOUT_S``; return True if SIGTERM sufficed.

    ``communicate()`` drains the stdout/stderr pipes while waiting, so a server
    logging during shutdown cannot block on a full pipe. Leaving the ``with``
    block closes both pipes even when the process had already exited; an
    unclosed pipe is a ``ResourceWarning``, which fails the suite.
    """
    with proc:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.communicate(timeout=_TEARDOWN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _kill_server(proc)
            return False
    return True


#: Persistent model cache shared with a normal install — the default
#: ``get_models_dir()`` location (``archon_search/paths.py``), which
#: ``install/prewarm.py`` also populates.
_SHARED_MODELS_DIR: Path = Path.home() / ".archon-search" / "models"


def _link_model_cache(data_dir: Path) -> None:
    """Symlink ``{data_dir}/models`` at the persistent shared model cache.

    Every model cache in the tree derives from ``ARCHON_SEARCH_DATA_DIR`` —
    ``get_models_dir()`` (PyTorch embedder + cross-encoder reranker snapshots)
    and ``get_graph_models_dir()`` (pinned GLiNER checkpoint) both hang off ``<data>/models``
    (``archon_search/paths.py``). These fixtures point that env var at a throwaway
    ``tmp_path_factory`` dir, so without this link every smoke run re-downloads
    ~1.3 GB of weights from HuggingFace — which made this suite's latency
    budgets network-bound rather than compute-bound (a cold cross-encoder
    download turned the first ``POST /search`` into ~14 s against a 5 s bound,
    and the graph corpus pre-seed into ~195 s against a 60 s bound).
    """
    _SHARED_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    (data_dir / "models").symlink_to(_SHARED_MODELS_DIR)


def _write_corpus(corpus_dir: Path) -> None:
    for filename, text in _CORPUS_DOCS.items():
        (corpus_dir / filename).write_text(text)


def _seed_corpus(
    base_url: str, api_key: str, corpus_dir: Path, proc: subprocess.Popen, *, collection: str = "smoke"
) -> None:
    """POST /collections/ {path} then poll the job to DONE, then assert doc_count > 0.

    ``collection`` must match the basename of ``corpus_dir`` — the server derives
    the collection name from the ingested directory's path (see
    ``path_to_collection_name`` in ``routes_collections.py``).
    """
    headers = {"Authorization": f"Bearer {api_key}"}

    resp = httpx.post(
        f"{base_url}/collections/",
        json={"path": str(corpus_dir)},
        headers=headers,
        timeout=10,
    )
    assert resp.status_code == 202, (
        f"POST /collections/ failed to enqueue ingest: {resp.status_code} {resp.text}"
    )
    job_id = resp.json()["job_id"]

    deadline = time.monotonic() + _JOB_POLL_TIMEOUT_S
    job: dict = {}
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"corpus pre-seed job {job_id} failed: server process exited "
                f"during ingest (returncode={proc.returncode})"
            )
        try:
            job_resp = httpx.get(f"{base_url}/jobs/{job_id}", headers=headers, timeout=5)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
            raise RuntimeError(f"corpus pre-seed job {job_id} failed: server unreachable mid-ingest ({exc})") from exc
        job = job_resp.json()
        if job.get("status") in _TERMINAL_JOB_STATUSES:
            break
        time.sleep(_POLL_INTERVAL_S)
    else:
        raise RuntimeError(f"corpus pre-seed job {job_id} did not reach a terminal status within {_JOB_POLL_TIMEOUT_S}s")

    if job.get("status") != "DONE":
        raise RuntimeError(
            f"corpus pre-seed job {job_id} ended in status {job.get('status')} (error={job.get('error')})"
        )

    detail_resp = httpx.get(f"{base_url}/collections/{collection}", headers=headers, timeout=5)
    assert detail_resp.status_code == 200
    doc_count = detail_resp.json()["doc_count"]
    assert doc_count > 0, "corpus pre-seed produced doc_count == 0 — fixture misconfiguration"


def _wait_for_job(server: SmokeServer, job_id: str) -> dict:
    """Poll ``GET /jobs/{job_id}`` until the job reaches a terminal status; return its body."""
    deadline = time.monotonic() + _JOB_POLL_TIMEOUT_S
    while True:
        response = httpx.get(
            f"{server.base_url}/jobs/{job_id}", headers={"Authorization": f"Bearer {server.api_key}"}, timeout=5
        )
        assert response.status_code == 200, response.text
        job = response.json()
        if job["status"] in _TERMINAL_JOB_STATUSES:
            return job
        assert time.monotonic() < deadline, job
        time.sleep(_POLL_INTERVAL_S)


@pytest.fixture(scope="session")
def smoke_server(tmp_path_factory, smoke_fake_llm) -> Iterator[SmokeServer]:
    """Start a real ``archon-search serve`` subprocess, seed it, yield a handle.

    Session-scoped: one server subprocess is shared by every test in
    ``tests/smoke/`` (serialised via the ``xdist_group("smoke_e2e")`` marker
    each test module carries). Its config enables ``[hyde]`` and ``[rag_fusion]``
    against the session ``smoke_fake_llm`` and ``[openai_shim]`` (``_write_fake_llm_config``).

    Teardown: SIGTERM, wait up to 10s, escalate to SIGKILL and fail the test
    if the process does not exit cleanly.
    """
    port = _free_port()
    data_dir = tmp_path_factory.mktemp("smoke_data")
    corpus_dir = tmp_path_factory.mktemp("smoke", numbered=False)
    # secrets.token_hex(32) yields a 64-char lowercase-hex string; the
    # validator (key_manager.py:497 _validate_key) only requires lowercase
    # hex (no length constraint) — 64 chars is a property of token_hex(32),
    # not a validator requirement.
    api_key = secrets.token_hex(32)

    _write_corpus(corpus_dir)
    _write_fake_llm_config(data_dir, smoke_fake_llm.base_url)

    proc = _start_server(port=port, data_dir=data_dir, api_key=api_key)
    base_url = f"http://127.0.0.1:{port}"

    try:
        _seed_corpus(base_url, api_key, corpus_dir, proc)
    except Exception:
        _terminate(proc)
        raise

    server = SmokeServer(
        proc=proc,
        port=port,
        base_url=base_url,
        api_key=api_key,
        data_dir=data_dir,
        corpus_dir=corpus_dir,
    )

    yield server

    if not _terminate(proc):
        pytest.fail("server did not stop cleanly on SIGTERM")


# Graph-corpus docs: unlike ``_CORPUS_DOCS`` (generic prose that yields at most
# one entity per doc and therefore no co-occurrence edges), these sentences pack
# several engine-recognised named entities (PERSON/ORG/GPE) into each chunk so the
# real extraction pipeline produces MULTIPLE nodes AND co-occurrence edges. Only
# then does ``CommunityBuilder.build`` clear its ``len(nodes) < 2`` short-circuit
# and actually run Leiden clustering — the real S3 happy path T-1 exercises. A
# single-entity corpus would populate a node but never reach clustering.
_GRAPH_CORPUS_DOCS: dict[str, str] = {
    "team.txt": (
        "Alice works at Google in California. Bob also works at Google with "
        "Alice. Alice and Bob collaborate on the Kubernetes project at Google."
    ),
    "office.txt": (
        "Google is headquartered in Mountain View, California. Alice and Bob "
        "both moved to Mountain View to join the Kubernetes team at Google."
    ),
    # Non-English (Q28): the engine is multilingual, so the smoke corpus must not
    # be able to pass on English alone. An English-only engine extracts nothing here.
    "equipe.txt": (
        "Alice travaille chez Google en Californie. Le projet Kubernetes utilise "
        "Docker. Alice et Bob dependent de Kubernetes pour le projet Google."
    ),
}
# The typed, non-co-occurrence relationship types S26 names for this assert verbatim
# (mirrors ``_TYPED_RELATIONSHIPS`` in ``tests/test_graph_ner_real_artifact_lane.py``). The
# prose engine's full relation vocabulary is wider (calls/imports/defines/inherits/
# related_to, ``archon_search/prose_extraction_backend.py``'s
# ``_RELATION_LABEL_DESCRIPTIONS``) — this set is deliberately the S26-specified subset, not
# the full vocabulary. ``related_to``/``synonym_of`` are excluded regardless: the former
# comes from the co-occurrence loop and the latter from the synonym-enrichment pass
# (``GraphConfig.enrichment_auto`` defaults True), so accepting either would let the
# assertion below pass with zero real prose relations — the exact no-op it exists to catch.
_PROSE_RELATION_TYPES = frozenset({"uses", "implements", "depends_on"})
# Entity names that appear ONLY in ``equipe.txt``. Nothing in the English documents can
# produce either, so requiring one proves the French document actually reached the engine.
_FRENCH_ONLY_ENTITIES = frozenset({"docker", "californie"})


def _write_graph_corpus(corpus_dir: Path) -> None:
    for filename, text in _GRAPH_CORPUS_DOCS.items():
        (corpus_dir / filename).write_text(text)


#: Relation-confidence floor for the graph smoke server. The pinned checkpoint's
#: best typed relation on ``_GRAPH_CORPUS_DOCS`` is ``Kubernetes -[uses]-> Docker``
#: at 0.67, with ``Bob -[depends_on]-> Kubernetes`` at 0.66 — both below
#: ``GraphConfig.relation_confidence``'s 0.75 default, which is tuned for the
#: paragraph-scale prose of a real corpus rather than three seed sentences. Left at
#: the default, the fixture's prose-relation assertion below can never hold no matter
#: how the corpus is phrased. 0.5 keeps that assertion's full strength (it still
#: demands a real typed relation from the engine, and the model's own
#: highest-scoring ``related_to`` here is only 0.45) while clearing both real
#: relations by ~0.16.
_GRAPH_RELATION_CONFIDENCE: float = 0.5


def _write_graph_enabled_config(data_dir: Path) -> None:
    """Write the graph-enabled config to the path ``_subprocess_env`` points the
    subprocess at, before the server starts.

    ``_subprocess_env`` always sets ``ARCHON_SEARCH_CONFIG`` to
    ``{data_dir}/archon-search.toml`` (a path that does not exist by default,
    so ``load_config()`` falls back to defaults — see that function's comment).
    Writing this file at that same path before ``_start_server`` is called is
    the only hook needed to turn the graph feature on for a smoke server.
    """
    (data_dir / "archon-search.toml").write_text(
        "[graph]\nenabled = true\n"
        f"relation_confidence = {_GRAPH_RELATION_CONFIDENCE}\n"
    )


@pytest.fixture(scope="session")
def smoke_server_graph_enabled(tmp_path_factory) -> Iterator[SmokeServer]:
    """Like ``smoke_server``, but with ``[graph] enabled = true``.

    A separate server subprocess and corpus from ``smoke_server`` — the graph
    feature must be off by default for the rest of ``tests/smoke/``, so this
    cannot just be a config tweak on the shared fixture.

    Memory note: both this and ``smoke_server`` are session-scoped, so once a
    session touches tests that use each, BOTH server subprocesses stay alive
    until session teardown (``xdist_group("smoke_e2e")`` serialises test
    *execution* onto one worker, not fixture *lifetime*). That is bounded — at
    most two servers on the single smoke worker, only when both fixtures are
    actually requested in a run — and the smoke suite is opt-in
    (``uv run pytest tests/smoke/``), never part of the default suite.

    Graph extras guard: ``graph.enabled = true`` makes the server raise
    ``ConfigError`` at startup if gliner is absent. The ``graph`` extra is part
    of the ``dev`` group today (pulled in via its self-referencing
    ``archon-search[...,graph,code]`` entry in ``pyproject.toml``), so this
    ``importorskip`` is now a defensive guard for environments where that
    dev-group install was skipped, not the primary skip path. It is still done
    HERE, before the subprocess is spawned — a guard in a consuming test body
    runs only after this session fixture has already been set up, too late to
    convert a startup failure into a clean skip.

    Seeds a multi-entity corpus (``_GRAPH_CORPUS_DOCS``) into a collection named
    ``smoke_graph`` via the real REST API, so extraction runs through the real
    pipeline. Three assertions run before yielding:

    1. >= 2 nodes AND >= 1 edge, so a consumer is guaranteed a graph large
       enough for ``CommunityBuilder.build`` to reach Leiden clustering rather
       than its single-node short-circuit — the S3 happy path, not the S8
       empty-graph failure path.
    2. At least one edge carrying a ``_PROSE_RELATION_TYPES`` label, so a run
       where the engine returned no relations at all (and only co-occurrence
       and synonym edges exist) fails instead of passing silently.
    3. At least one ``_FRENCH_ONLY_ENTITIES`` node, so the multilingual claim
       is actually exercised. Note: only ``equipe.txt`` (French) contains
       uses/implements/depends_on phrasing, so assertions 2 and 3 both hinge on
       it — the English documents alone satisfy assertion 1 but not 2.
    """
    pytest.importorskip("gliner")
    # Q28 also asked for a missing-ARTIFACT skip beside this missing-package one. Deliberately
    # not implemented, but NOT because the artifact is unfindable: `install/prewarm.py`'s
    # `_prewarm_graph_model` DOES pre-place it, under the deterministic revision-pinned
    # `get_graph_models_dir()` tree (`archon_search/paths.py`), and `archon-search.toml.example`
    # tells operators the wizard does exactly that. The reason is that absence is not a skip
    # condition here: `GLiNER.from_pretrained` falls back to fetching the checkpoint on first
    # ingest, so an un-prewarmed host still runs the real path (downloading ~1.2 GB once). Only
    # an OFFLINE un-prewarmed host actually degrades — ingest falls back to code-symbol-only —
    # and the prose-relation assert below reports that as a failure rather than hiding it
    # behind a skip.

    port = _free_port()
    data_dir = tmp_path_factory.mktemp("smoke_data_graph")
    corpus_dir = tmp_path_factory.mktemp("smoke_graph", numbered=False)
    api_key = secrets.token_hex(32)

    _write_graph_corpus(corpus_dir)
    _write_graph_enabled_config(data_dir)

    proc = _start_server(port=port, data_dir=data_dir, api_key=api_key)
    base_url = f"http://127.0.0.1:{port}"

    try:
        _seed_corpus(base_url, api_key, corpus_dir, proc, collection="smoke_graph")
        graph_resp = httpx.get(
            f"{base_url}/graph/smoke_graph",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=5,
        )
        assert graph_resp.status_code == 200, (
            f"fixture sanity: GET /graph/smoke_graph failed: "
            f"{graph_resp.status_code} {graph_resp.text}"
        )
        graph = graph_resp.json()
        assert graph["node_count"] >= 2, (
            f"graph-enabled corpus pre-seed produced {graph['node_count']} node(s); "
            "need >= 2 so CommunityBuilder.build reaches Leiden clustering, not its "
            "single-node short-circuit — fixture misconfiguration"
        )
        assert graph["edge_count"] >= 1, (
            f"graph-enabled corpus pre-seed produced {graph['edge_count']} edge(s); "
            "need >= 1 co-occurrence edge for meaningful clustering — fixture misconfiguration"
        )
        # Q28: `edge_count >= 1` passes on co-occurrence alone, which is exactly the
        # silent-no-op the engine swap can regress into — the extractor emits `related_to`
        # for any two entities sharing a chunk even when the model asserts no relation.
        # Requiring one edge with a PROSE relation label is the assertion that fails on that.
        # `graph["edges"]` is capped at `max_inspection_edges`, so report ITS length, not
        # `edge_count` (the uncapped total) — only the capped list was scanned.
        edges = graph["edges"]
        typed = [e for e in edges if e["relationship_type"] in _PROSE_RELATION_TYPES]
        assert typed, (
            f"graph-enabled corpus pre-seed: none of the {len(edges)} inspected edge(s) "
            f"(of {graph['edge_count']} total, capped at max_inspection_edges) carries a "
            f"prose relation label {sorted(_PROSE_RELATION_TYPES)} — the prose engine "
            "returned no relations. `related_to` co-occurrence and `synonym_of` enrichment "
            "edges both appear without the engine extracting anything"
        )
        # Q28: the smoke corpus must not be able to pass on English alone. Neither English
        # document contains uses/implements/depends_on phrasing, so the prose-relation
        # assertion just above already hinges on `equipe.txt` — this assertion additionally
        # requires an entity that only `equipe.txt` can produce, so a French extraction miss
        # fails the fixture on both grounds rather than just one.
        names = {n["entity_name"].strip().lower() for n in graph["nodes"]}
        assert names & _FRENCH_ONLY_ENTITIES, (
            "graph-enabled corpus pre-seed produced no entity unique to the French document "
            f"(expected one of {sorted(_FRENCH_ONLY_ENTITIES)}, got {sorted(names)}) — the "
            "multilingual engine extracted nothing from `equipe.txt`"
        )
    except Exception:
        _terminate(proc)
        raise

    server = SmokeServer(
        proc=proc,
        port=port,
        base_url=base_url,
        api_key=api_key,
        data_dir=data_dir,
        corpus_dir=corpus_dir,
    )

    yield server

    if not _terminate(proc):
        pytest.fail("server did not stop cleanly on SIGTERM")
