from click.testing import CliRunner

from archon_search.cli.main import main


def test_help_exits_zero() -> None:
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0


def test_unknown_command_exits_nonzero() -> None:
    result = CliRunner().invoke(main, ["bogus"])
    assert result.exit_code != 0


def test_help_lists_all_subcommands() -> None:
    result = CliRunner().invoke(main, ["--help"])
    for cmd in ("install", "uninstall", "start", "stop", "status", "ingest", "sync", "collection", "config", "maintenance", "graph"):
        assert cmd in result.output, f"{cmd!r} missing from --help output"


def test_graph_lazy_load_resolves() -> None:
    result = CliRunner().invoke(main, ["graph", "--help"])
    assert result.exit_code == 0
    assert "graph" in result.output


def test_swc_command_help_runs_and_lists_the_documented_options() -> None:
    result = CliRunner().invoke(main, ["search-with-context", "--help"])
    assert result.exit_code == 0
    for option in (
        "--collection", "--context-window", "--top-k", "--file-type", "--source-path-prefix", "--source-path-glob",
        "--indexed-after", "--indexed-before", "--language", "--include-metadata", "--hyde", "--rag-fusion",
        "--scope-filter", "--acl-context", "--json", "--api-url", "--api-key",
    ):
        assert option in result.output, f"{option!r} missing from search-with-context --help"
    assert "--graph-mode" not in result.output
    assert "--collections" not in result.output
