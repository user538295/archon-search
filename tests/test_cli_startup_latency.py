"""Import-boundary regression guard for CLI startup latency (BE-4).

Spawns a fresh interpreter subprocess running ``archon-search config show``
(a lightweight command) and asserts that the ML/agent packages that would
cause startup latency are NOT in ``sys.modules`` after the command runs.

These tests are subprocess-only.  In-process CliRunner shares ``sys.modules``
with the test runner (the xdist worker already imported archon_search and its
transitive deps), so CliRunner cannot reliably prove absence — see plan Q4.

Packages guarded:
- ``claude_agent_sdk`` — no longer a dependency (BE-28); nothing may bring it back at start-up (S1, S6, S49)
- ``torch`` / ``transformers`` — deferred into the model loaders; ``serve()`` defers ``run_server`` (BE-2, S1)
- ``archon_search.llm_client`` — absent after ``config show`` (BE-2)
- ``anthropic`` / ``openai`` / ``ollama`` — absent after ``config show``, and not loaded by importing every
  ``llm_client`` module either (BE-13): the wrappers import their SDK on the first call

NOT guarded:
- ``mcp`` — enters only via ``server/mcp.py`` (lazy FastMCP mount at serve
  time), never at CLI import-time; was never in sys.modules for lightweight
  commands before or after this feature — see plan Q4 and learnings
  2026-07-18.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# xdist_group serialises the tests in this file onto one worker so the
# module-scoped ``loaded_modules`` fixture is never split across workers.
# The subprocess spawned here is intentionally lightweight — ``config show``
# must NOT load torch, transformers or the provider SDKs (that is what the tests prove),
# so this is not the ~2 GB model-loading subprocess that caused the 2026-07-05
# OOM crash.  A unique group name is therefore correct: there is no genuinely
# heavy-subprocess family to join, and joining a mock-based in-process group
# (e.g. "install") would misrepresent what those tests do.
pytestmark = pytest.mark.xdist_group("startup_latency")

# ---------------------------------------------------------------------------
# Internal script injected into the subprocess
# ---------------------------------------------------------------------------

_INSPECT_SCRIPT = """\
import sys
from archon_search.cli.main import main
from click.testing import CliRunner

runner = CliRunner()
result = runner.invoke(main, ["config", "show"])

# Delimiter must be on its own line so parsing is unambiguous even if the
# command's stdout contains commas.
print("---SYS_MODULES---")
print(",".join(sorted(sys.modules.keys())))

sys.exit(result.exit_code)
"""


def _run_lightweight_cmd() -> set[str]:
    """Spawn a fresh Python interpreter, run ``config show``, return sys.modules keys."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        env = {
            **os.environ,
            # Isolate the subprocess from the developer's real config so the
            # command never reads a real TOML that might pull in optional deps.
            "ARCHON_SEARCH_DATA_DIR": str(tmp),
            "ARCHON_SEARCH_CONFIG": str(tmp / "archon-search.toml"),
            # Prevent ARCHON_SEARCH_API_KEY leaking from the test environment
            # and keep it deterministic.
            "ARCHON_SEARCH_API_KEY": "0" * 64,
        }
        # Remove ANTHROPIC_API_KEY so description generation never fires.
        env.pop("ANTHROPIC_API_KEY", None)

        result = subprocess.run(
            [sys.executable, "-c", _INSPECT_SCRIPT],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    assert result.returncode == 0, (
        f"Subprocess exited with code {result.returncode}.\n"
        f"stdout: {result.stdout!r}\n"
        f"stderr: {result.stderr!r}"
    )

    # Parse the sys.modules block from the output.
    marker = "---SYS_MODULES---"
    assert marker in result.stdout, (
        f"Subprocess stdout did not contain the '{marker}' delimiter.\n"
        f"stdout: {result.stdout!r}\n"
        f"stderr: {result.stderr!r}"
    )
    modules_line = result.stdout.split(marker, 1)[1].strip().split("\n")[0]
    loaded = set(modules_line.split(",")) if modules_line else set()
    # Positive control: the subprocess must have loaded at least the CLI entry
    # point and its eagerly-imported serve subcommand — if this fails, the
    # parsing logic is broken or the subprocess crashed silently before printing
    # the delimiter, making every absence assertion below vacuously true.
    #
    # Note on serve.py dependency: main.py eagerly imports all subcommand
    # modules at group-build time except ``graph_cmd`` (lazy via
    # _LazyGraphGroup, brief 200).  ``archon_search.cli.serve`` remains eager,
    # so it is always present — use it as the positive control.  If serve.py
    # is ever lazy-loaded too, update this guard and the PyTorch test comment.
    assert "archon_search.cli.main" in loaded, (
        "Positive control failed: 'archon_search.cli.main' not in sys.modules "
        f"output — the subprocess output may be malformed.\nmodules_line={modules_line!r}"
    )
    assert "archon_search.cli.serve" in loaded, (
        "Positive control failed: 'archon_search.cli.serve' not in sys.modules "
        "output — main.py no longer eagerly imports serve.py, so the PyTorch "
        "absence guard below would pass vacuously.  Either restore the eager "
        "import or update this test to reflect the new import structure."
    )
    return loaded


# ---------------------------------------------------------------------------
# Module-scoped fixture — subprocess is spawned once and shared across tests
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def loaded_modules() -> set[str]:
    """Spawn the subprocess once and return the set of loaded module names.

    Module scope ensures the subprocess is not spawned redundantly for every
    test in this file.
    """
    return _run_lightweight_cmd()


# ---------------------------------------------------------------------------
# Regression guard: lightweight command must NOT load the ML/agent stack
# ---------------------------------------------------------------------------


def test_lightweight_cli_start_does_not_import_sdk(loaded_modules: set[str]) -> None:
    """S1, S6, S49: ``claude_agent_sdk`` must be absent from sys.modules after
    ``archon-search config show``.

    The package is no longer declared in ``pyproject.toml`` and the description
    generator reaches a model through ``archon_search.llm_client``, so no module
    may import it (``tests/test_sdk_not_declared.py`` scans every import
    statement).  This guard fails only where the package is still installed (a
    stale environment) and something imports it at start-up; on a clean
    environment such an import crashes ``config show`` at the exit-code check.
    """
    assert "claude_agent_sdk" not in loaded_modules, (
        "'claude_agent_sdk' appeared in sys.modules after 'archon-search config show'. "
        "The package was removed in BE-28; find the module that imports it."
    )


def test_lightweight_cmd_no_graph_cmd_module(loaded_modules: set[str]) -> None:
    """Brief 200: ``archon_search.cli.graph_cmd`` must be absent from
    sys.modules after ``archon-search config show``.

    Before brief 200, main.py imported graph_cmd at module level, loading it
    for every CLI command including lightweight ones.  After the fix, graph_cmd
    is registered lazily via _LazyGraphGroup.get_command() and loaded only when
    the 'graph' subcommand is actually invoked.
    """
    assert "archon_search.cli.graph_cmd" not in loaded_modules, (
        "'archon_search.cli.graph_cmd' appeared in sys.modules after "
        "'archon-search config show'.  The graph_cmd import has leaked back "
        "to module scope — check archon_search/cli/main.py and ensure "
        "_LazyGraphGroup.get_command() defers the import."
    )


def test_lightweight_cmd_no_pytorch_runtime(loaded_modules: set[str]) -> None:
    """``torch`` and ``transformers`` must be absent from sys.modules after
    ``archon-search config show``.

    ``server/app.py`` imports ``embedder``, ``reranker`` and ``model_validation``;
    each defers its PyTorch imports into the model loaders, so no CLI command pays
    the PyTorch import cost at startup.  This test guards that invariant.

    Note: ``mcp`` is NOT guarded here — it enters only via ``server/mcp.py``
    (a lazy FastMCP mount at serve time), never at CLI import-time; it was
    absent before and after this feature — see plan Q4.
    """
    leaked = sorted({"torch", "transformers"} & loaded_modules)
    assert not leaked, (
        f"{leaked} appeared in sys.modules after 'archon-search config show'. "
        "A PyTorch import has leaked back to module scope — check "
        "archon_search/torch_runtime.py, embedder.py and reranker_loading.py."
    )


def test_lightweight_cmd_does_not_import_llm_client_package(loaded_modules: set[str]) -> None:
    """``archon_search.llm_client`` must be absent from sys.modules after ``archon-search config show``.

    The shared LLM client package is imported by the callers that actually call a model (HyDE, RAG
    Fusion, graph, description), not by a command that never does. The positive control in
    ``_run_lightweight_cmd`` (``cli.main`` and ``cli.serve`` loaded) keeps this absence check from
    passing vacuously.
    """
    leaked = sorted(name for name in loaded_modules if name.startswith("archon_search.llm_client"))
    assert not leaked, (
        f"{leaked} appeared in sys.modules after 'archon-search config show'. "
        "The shared LLM client package has leaked into CLI start-up — check which module imports it "
        "at module scope and move the import to the point of use."
    )


_PROVIDER_SDKS = ("anthropic", "openai", "ollama")
_WRAPPER_MODULE_SUFFIX = "_client"
_MIN_WRAPPER_MODULES = 5  # anthropic, claude_cli, llama_cpp, ollama, openai
_SUBPROCESS_TIMEOUT_SECONDS = 60

_IMPORT_EVERY_CLIENT_MODULE_SCRIPT = """\
import importlib
import pkgutil
import sys

import archon_search.llm_client as package

imported = [module.name for module in pkgutil.iter_modules(package.__path__, "archon_search.llm_client.")]
for name in imported:
    importlib.import_module(name)
import archon_search.server.llm_composition  # noqa: F401  (builds the clients of every provider)
import archon_search.server.description_startup  # noqa: F401  (the startup validator checks provider packages by name)
import archon_search.server.provider_dependency  # noqa: F401  (imports a provider package only inside a function)
leaked = sorted(set({sdks!r}) & set(sys.modules))
sys.stdout.write(",".join(leaked) + "|" + ",".join(imported))
"""


def test_lightweight_cmd_does_not_import_the_provider_sdks(loaded_modules: set[str]) -> None:
    """The ``anthropic``, ``openai`` and ``ollama`` SDKs must be absent from sys.modules after ``archon-search config show``.

    A command that never calls a model pays for no SDK, whoever would import it: this check names no module of its own.
    The next test covers the shared client's own modules.
    """
    leaked = sorted(set(_PROVIDER_SDKS) & loaded_modules)
    assert not leaked, (
        f"{leaked} appeared in sys.modules after 'archon-search config show'. "
        "A provider SDK is imported at module scope somewhere on the CLI start-up path."
    )


def test_importing_every_llm_client_module_loads_no_provider_sdk() -> None:
    """Importing every ``archon_search.llm_client`` module and the composition root loads no provider SDK.

    The wrappers import their SDK on the first call, never at module scope, so a new wrapper module (found by the
    package walk, not a list) that imports its SDK at the top fails here even though ``config show`` never loads it.
    The subprocess reports the modules it walked, so a walk that finds no wrapper cannot pass vacuously.
    """
    completed = subprocess.run(
        [sys.executable, "-c", _IMPORT_EVERY_CLIENT_MODULE_SCRIPT.format(sdks=_PROVIDER_SDKS)],
        capture_output=True,
        text=True,
        check=False,
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == 0, completed.stderr
    leaked, _, walked = completed.stdout.partition("|")
    wrappers = [name for name in walked.split(",") if name.endswith(_WRAPPER_MODULE_SUFFIX)]
    assert len(wrappers) >= _MIN_WRAPPER_MODULES, f"the package walk found only {wrappers}"
    assert leaked == "", f"{leaked} imported at module scope by archon_search/llm_client/*.py"


_IMPORT_JOBS_CMD_SCRIPT = """\
import sys

import archon_search.cli.jobs_cmd  # noqa: F401

sys.stdout.write(",".join(sorted(sys.modules)))
"""
_JOBS_CMD_FORBIDDEN_MODULE_PREFIXES = ("archon_search.services", "archon_search.server", "torch", "transformers")


def test_importing_the_jobs_command_module_loads_no_service_server_or_pytorch_module() -> None:
    """S21: ``cli/jobs_cmd.py`` is an HTTP client: importing it alone pulls in no server-side module."""
    completed = subprocess.run(
        [sys.executable, "-c", _IMPORT_JOBS_CMD_SCRIPT],
        capture_output=True,
        text=True,
        check=False,
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == 0, completed.stderr
    loaded = set(completed.stdout.split(","))
    assert "archon_search.cli.jobs_cmd" in loaded, "positive control: the module must have been imported"
    leaked = sorted(name for name in loaded if name.startswith(_JOBS_CMD_FORBIDDEN_MODULE_PREFIXES))
    assert not leaked, f"{leaked} imported by archon_search/cli/jobs_cmd.py or its imports"
