"""Documentation contract tests pinning README claims about the MCP tool
count and names, the default server port, and the auth-exempt path set
against the actual source."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from archon_search.config import SearchConfig, load_config
from archon_search.server.middleware_auth import _EXEMPT_PATHS

_REPO_ROOT = Path(__file__).parents[1]
README_PATH = _REPO_ROOT / "README.md"
MCP_PATH = _REPO_ROOT / "archon_search" / "server" / "mcp.py"


# ``@app.tool(`` opens every registration, with or without arguments: a multi-line decorator such as
# ``@app.tool(annotations=...)`` must be counted and named like a bare ``@app.tool()``.
_TOOL_DECORATOR = "@app.tool("
_TOOL_NAME = re.compile(r"@app\.tool\([^)]*\)\s*\n\s*async def (\w+)")


def _scan_tool_registrations(mcp_source: str) -> tuple[int, int, list[str]]:
    """Return ``(unconditional, gated, names)``: the tools registered always, those under ``if key_store is not None:``, every name."""
    mcp_lines = mcp_source.splitlines()
    gate_index = next(
        i for i, line in enumerate(mcp_lines) if "if key_store is not None:" in line
    )
    gate_indent = len(mcp_lines[gate_index]) - len(mcp_lines[gate_index].lstrip())
    gate_end_index = next(
        i
        for i, line in enumerate(mcp_lines[gate_index + 1 :], start=gate_index + 1)
        if line.strip() and (len(line) - len(line.lstrip())) <= gate_indent
    )

    tool_line_indexes = [i for i, line in enumerate(mcp_lines) if _TOOL_DECORATOR in line]
    gated = sum(1 for i in tool_line_indexes if gate_index < i < gate_end_index)
    return len(tool_line_indexes) - gated, gated, _TOOL_NAME.findall(mcp_source)


def test_readme_mcp_tool_count_matches_source() -> None:
    mcp_source = MCP_PATH.read_text(encoding="utf-8")
    unconditional, gated, tool_names = _scan_tool_registrations(mcp_source)

    assert unconditional + gated == 27, f"expected 27 @app.tool( registrations, found {unconditional + gated}"
    assert unconditional == 23
    assert gated == 4
    assert len(tool_names) == 27

    readme = README_PATH.read_text(encoding="utf-8")
    assert re.search(r"23 tools always register", readme)
    assert re.search(r"\b27 total\b", readme)

    for name in tool_names:
        assert re.search(rf"`{name}`", readme), f"README MCP tools section must document `{name}`"
    assert {"resume_job", "cancel_job"} <= set(tool_names)


def test_scan_counts_a_multiline_annotated_tool_decorator() -> None:
    source = """
def create_app():
    @app.tool()
    async def plain() -> None: ...

    @app.tool(
        annotations={"readOnlyHint": False, "destructiveHint": True},
    )
    async def annotated(job_id: str) -> None: ...

    if key_store is not None:
        @app.tool(annotations={"openWorldHint": False})
        async def gated_annotated() -> None: ...

        @app.tool()
        async def gated_plain() -> None: ...

    return app
"""

    unconditional, gated, names = _scan_tool_registrations(source)

    assert (unconditional, gated) == (2, 2)
    assert names == ["plain", "annotated", "gated_annotated", "gated_plain"]


def test_readme_default_port_matches_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ARCHON_SEARCH_HOST", raising=False)
    monkeypatch.delenv("ARCHON_SEARCH_PORT", raising=False)

    readme = README_PATH.read_text(encoding="utf-8")
    default_host = SearchConfig.__dataclass_fields__["host"].default
    default_port = SearchConfig.__dataclass_fields__["port"].default
    assert f"{default_host}:{default_port}" in readme, (
        f"README must reference the actual default host/port {default_host}:{default_port}"
    )

    native_serve_host = load_config(tmp_path / "nonexistent.toml", serve=True).host
    assert native_serve_host == default_host
    monkeypatch.setenv("ARCHON_SEARCH_CONTAINER", "1")
    container_serve_host = load_config(tmp_path / "nonexistent.toml", serve=True).host
    assert container_serve_host == "0.0.0.0"
    for serve_host in (native_serve_host, container_serve_host):
        assert f"{serve_host}:{default_port}" in readme, (
            f"README Quick Start must reference the real `serve` bind address {serve_host}:{default_port}"
        )


def test_readme_documents_auth_exempt_paths() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    auth_section = readme.split("## Authentication", 1)[1].split("## Configuration", 1)[0]
    for path in _EXEMPT_PATHS:
        assert path in auth_section, f"README Authentication section must list exempt path {path}"
