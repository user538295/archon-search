**Purpose**: Get a new contributor from a fresh clone to a running, queryable `archon-search` server in under ten minutes.
**Audience**: Developers onboarding to the project; medior-level Python familiarity assumed.
**Status**: Draft
**Last reviewed**: 2026-11-10
**Next review**: 2027-02-10

# Quick Start

This guide covers a developer install from source. For the PyPI install path, see `../README.md`.

## Principles

1. **`uv` is the only supported workflow.** Run everything through `uv sync` and `uv run`. Mixing `pip` against the same checkout will drift.
2. **State lives under `~/.archon-search/`.** Config, API key, indexes, and logs all live there. Nothing in the repo gets mutated at runtime.
3. **Only `GET /health` and `GET /ready` are unauthenticated.** Everything else requires a bearer token (`/docs`, `/redoc` and `/openapi.json` too, unless `[server].docs_enabled = true`).
4. **The OpenAPI document is the contract.** When in doubt, read `GET /openapi.json` (or browse `GET /docs`).
5. **Don't bake `--no-cov` or hardcoded versions into the project.** Both are forbidden by the engineering constraints (see `Architecture/010_engineering_principles_and_constraints.md`).

## Prerequisites

- Python `>=3.13`
- `uv` installed (`https://docs.astral.sh/uv/`)
- `git`

## 1. Clone and Install

```bash
git clone https://github.com/user538295/archon-search.git
cd archon-search
uv sync --dev
```

`uv sync --dev` installs runtime dependencies plus the `dev` dependency group declared in `pyproject.toml` (the test tooling — `pytest`, `pytest-asyncio`, `pytest-cov`, `pytest-xdist`, `hypothesis` and others — and the provider and feature extras, so no test skips; consult `pyproject.toml` for the authoritative list).

## 2. Run the Server

`archon-search` (entry point `archon_search.cli.main:main`) is a Click **command group** with subcommands (`wizard`, `install`, `uninstall`, `start`, `stop`, `serve`, `status`, `ingest`, `sync`, `collection`, `config`, `key`, `graph`, `jobs`, `export`, `import`, `backup`, `maintenance`, `search`, `search-with-context`, `explain`, `route`; `archon-search --help` lists them). Invoking `uv run archon-search` with no subcommand prints the Click help and exits — it does **not** start the server.

For a foreground developer run, use `serve` (or the module entry point, `uv run python -m archon_search.server`):

```bash
uv run archon-search serve
```

`serve` loads the config and runs `uvicorn` in the foreground against the FastAPI app on the configured host/port (default `http://127.0.0.1:8765`: `127.0.0.1` natively, `0.0.0.0` only inside the container image). The module entry point calls `run_server(load_config())` in `archon_search/server/__main__.py`.

`uv run archon-search start` is **not** an in-process server boot: it loads/validates config, then delegates to the platform service manager (`launchctl start` on macOS, `systemctl --user start` on Linux) via `_get_service().start()`. It therefore requires a prior `uv run archon-search wizard` (or `install`) to register the service — otherwise it fails.

On first start the server:

- creates `~/.archon-search/` if it does not exist (the key bootstrap creates it when generating a new key; if `ARCHON_SEARCH_API_KEY` is set, opening the LanceDB store creates it, with its parents, as part of the database path);
- generates an API key and writes it to `~/.archon-search/.search.env` with file mode `600` (POSIX);
- opens the LanceDB store at `~/.archon-search/search/` (the default `db_path`).

## 3. Find or Override the API Key

The key bootstrap is handled by `archon_search/key_manager.py`. Resolution order:

1. **`ARCHON_SEARCH_API_KEY` environment variable** (highest priority — useful for Docker / CI / multi-host). It must be lowercase hex of at least 32 characters; any other value makes the server refuse to start.
2. **`ARCHON_SEARCH_KEY_FILE` environment variable** redirects which file the server reads.
3. **Default file**: `~/.archon-search/.search.env` (mode `600` on POSIX).

To read the bootstrapped key for local use:

```bash
cat ~/.archon-search/.search.env
```

To inject a key for the current shell session:

```bash
export ARCHON_SEARCH_API_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"   # >= 32 lowercase hex characters
```

## 4. Locate the Config File

Server configuration lives in `<data-dir>/archon-search.toml` — `~/.archon-search/archon-search.toml` unless `ARCHON_SEARCH_DATA_DIR` is set. To override the path, set `ARCHON_SEARCH_CONFIG` (absolute or tilde-prefixed; relative paths resolve against the working directory).

A fully annotated reference is checked in at `../archon-search.toml.example`. Notable sections: `[server]`, `[database]`, `[routing]`, `[collections]`, `[logging]`, `[telemetry]`. Telemetry is **opt-in and off by default**; see `../README.md` "Telemetry (opt-in)" for the full surface.

**Install profiles (C0):** `archon-search wizard` selects a tiered model profile at install time (`minimal`, `balanced`, or `max`); `archon-search install` only registers and starts the service afterwards and has no `--profile` flag. The chosen profile sets `[database].profile`, `embedding_model`, `reranker_model`, and `multilingual` in the config. For a non-interactive developer install:

```bash
uv run archon-search wizard --profile minimal --non-interactive --skip-preload
```

## 5. Verify the Server Is Up

```bash
curl http://127.0.0.1:8765/health
```

`GET /health` (it returns only `{"status": "running"}`) and `GET /ready` are unauthenticated. Every other endpoint requires `Authorization: Bearer <key>`; `/docs` and `/redoc` do not exist unless `[server].docs_enabled = true`. The default key is the admin key (`/keys/rotate`, `/sync`, `/telemetry/*` and the other admin routes answer `403` to a namespace key); the key must be at least 32 lowercase hex characters.

`/health` answers `200` as soon as the process is up, but `/ready` answers `503` until storage is connected, the startup model warm-up and the background model validation finished and the startup sync finished — poll `/ready` until it answers `200` before sending traffic.

Interactive API explorer (only when `[server].docs_enabled = true`; off by default):

```
http://127.0.0.1:8765/docs
```

Machine-readable schema (the authoritative REST contract; needs the bearer token unless `[server].docs_enabled = true`):

```bash
curl -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" http://127.0.0.1:8765/openapi.json
```

## 6. Hit `/search`

First populate a collection. The fastest path from the CLI is:

```bash
uv run archon-search collection add <path>
```

`collection add` takes a single path argument: it appends the path to `[collections] collections` in `<data-dir>/archon-search.toml` (default `~/.archon-search/archon-search.toml`; `ARCHON_SEARCH_CONFIG` overrides), names the collection after the folder (a longer name such as `b_docs` when another configured folder holds it), and ingests the directory. It needs a running server and an admin key; `--model <name>` picks the collection's embedding model, `--wait` follows the ingest job and `--json` prints the job. Alternatively, drive it over HTTP via the `/collections` and ingest endpoints (see `GET /openapi.json`).

With a collection already ingested:

```bash
curl -X POST http://127.0.0.1:8765/search \
  -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"collection": "docs", "query": "how does the router work?"}'
```

Note: the optional `top_k` field of the request body is the number of results. Omitted (or `null`), the count is `top_k_return` from `[database]` in `<data-dir>/archon-search.toml` (see §4); a value below 1 or above `[search].top_k_max` (default `100`) is a `422`. See `../BREAKING.md` for the change.

## 7. Run the Tests

The default test command:

```bash
uv run pytest
```

This run excludes the `live_benchmark`, `smoke`, `live_eval`, `docling`, `graph_real_artifact`, and `runtime_parity` markers (the `addopts` `-m` filter in `pyproject.toml`); `live`, `eval`, `benchmark`, and `integration` markers run in the default suite and skip gracefully when their infrastructure is absent. It enforces `--cov-fail-under=85` and runs tests in parallel via `pytest-xdist` (`-n 8 --dist=loadgroup`; raised from 4 on 2026-07-20 — the default suite stubs the model backends so each worker is only ~0.3 GB; never `-n auto`, see the testing policy in `CLAUDE.md`). For an even faster local run on macOS, `bash scripts/test-fast.sh` runs the suite on a RAM disk. To skip coverage while iterating locally:

```bash
uv run pytest --no-cov
```

To run serially (required for fail-fast and stdout passthrough):

```bash
uv run pytest -n0          # serial mode
uv run pytest -n0 -x       # stop on first failure
uv run pytest -n0 -s       # show stdout (suppressed by xdist)
```

Marker-gated suites (run explicitly when relevant):

```bash
uv run pytest -m eval --thresholds-path tests/eval/thresholds.toml tests/eval/test_eval_suite.py
uv run pytest -m integration
uv run pytest -m live
uv run pytest -m benchmark   # needs a running server; auto-skips if unreachable
```

`live_benchmark` and `smoke` are excluded from the default run and must be run separately (`live_benchmark` needs the two benchmark models in `~/.archon-search/models`; `python -m tests._live_model_cache` downloads them and the pinned gpt2 tokenizer of the token ceiling tests):

```bash
uv run pytest -m live_benchmark tests/eval/live_benchmark/ --no-cov
uv run pytest tests/smoke/ --no-cov
```

The other excluded markers, including `runtime_parity` (real PyTorch weights against frozen reference outputs), are described in `Architecture/200_testing_strategy.md`.

## Common Pitfalls

- **401 on every call.** You forgot the bearer header, or `ARCHON_SEARCH_API_KEY` points at a stale key. Re-read the file or unset the env var.
- **Config changes ignored.** The server reads config at start; restart after editing `~/.archon-search/archon-search.toml`.
- **`export_enabled = true` in `[telemetry]`.** This is coerced to `false` at config load with a warning (`archon_search/config.py`); external telemetry export is a non-goal in v1 — see `Architecture/000_introduction_and_guiding_principles.md` non-goals.
- **Coverage failure on a partial test run.** `--cov-fail-under=85` applies to the default single-run invocation only. Split / matrix runs must `coverage combine` before applying the threshold.

## Where to Go Next

- **Component map and module seams**: `Architecture/100_system_architecture_overview.md` is the canonical next read.
- **Vision and non-goals**: `Architecture/000_introduction_and_guiding_principles.md`.
- **Engineering constraints** (versioning, coverage, structural invariants): `Architecture/010_engineering_principles_and_constraints.md`.
- **Forward plan**: `Backlog/03_world_class_roadmap.md`.
- **Compatibility log**: `../BREAKING.md`.
- **Evaluation harness maintenance** (fixtures, thresholds, waivers): `../tests/eval/README.md`.
